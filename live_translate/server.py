"""Glue: capture -> Gemini (optionally Groq STT first), pushed to the UI over a websocket."""

from __future__ import annotations

import asyncio
import os
import re
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from .audio import SpeechCapture
from .brain import Brain
UI_FILE = Path(__file__).parent / "ui" / "index.html"


class Hub:
    def __init__(self):
        self.clients: set[WebSocket] = set()

    async def send(self, msg: dict) -> None:
        dead = []
        for ws in self.clients:
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


def create_app() -> FastAPI:
    hub = Hub()
    engine_kind = os.getenv("ENGINE", "gemini").lower()
    local = engine_kind == "local"
    has_gemini = bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))

    device = os.getenv("AUDIO_DEVICE")
    capture = SpeechCapture(
        device=int(device) if device not in (None, "") else None,
        silence_ms=int(os.getenv("SILENCE_MS") or ("450" if local else "700")),
        max_seconds=float(os.getenv("MAX_SEGMENT_SECONDS") or 20),
        sensitivity=float(os.getenv("VAD_SENSITIVITY") or 3.0),
        partial_ms=int(os.getenv("PARTIAL_MS") or 400) if local else 0,
    )
    user_language = os.getenv("USER_LANGUAGE", "English")
    # Gemini: does everything in cloud mode; only reply suggestions (optional) in local mode.
    brain = None
    if has_gemini and not (local and os.getenv("LOCAL_REPLIES", "1") in ("0", "false", "False")):
        brain = Brain(
            model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            reply_model=os.getenv("GEMINI_REPLY_MODEL") or None,
            user_language=user_language,
            thinking_level=os.getenv("GEMINI_THINKING", "minimal"),
            game=os.getenv("GAME", ""),
            expected_languages=os.getenv("SOURCE_LANGUAGE") or os.getenv("EXPECTED_LANGUAGES", ""),
        )
    engine = None
    if local:
        from .local_engine import DEFAULT_NLLB, DEFAULT_WHISPER, LocalEngine

        engine = LocalEngine(
            whisper_path=os.getenv("WHISPER_MODEL_DIR") or DEFAULT_WHISPER,
            nllb_path=os.getenv("NLLB_MODEL_DIR") or DEFAULT_NLLB,
            source_language=os.getenv("SOURCE_LANGUAGE", ""),
            user_language=user_language,
            device=os.getenv("LOCAL_DEVICE", "auto"),
            game=os.getenv("GAME", ""),
        )
    # Cloud mode option: a separate STT (Groq Whisper) before Gemini.
    stt = None
    if not local and os.getenv("STT_PROVIDER", "gemini").lower() == "groq":
        from .stt import SpeechToText

        stt = SpeechToText(model=os.getenv("STT_MODEL", "whisper-large-v3-turbo"))
    state = {"last_lang": None, "last_code": None, "ready": not local}
    finalized: set[int] = set()

    async def send_replies(mid: int, contents: list, t0: float) -> None:
        replies = await asyncio.to_thread(brain.suggest, contents)
        await hub.send({"type": "replies", "id": mid, "replies": [r.model_dump() for r in replies],
                        "reply_ms": int((time.perf_counter() - t0) * 1000)})

    async def handle_local(seg) -> None:
        mid = seg.seg_id
        t0 = time.perf_counter()
        r = await asyncio.to_thread(engine.process, seg.samples, True)
        finalized.add(mid)
        if r is None:
            await hub.send({"type": "drop", "id": mid})
            return
        state["last_lang"], state["last_code"] = r.language, r.language_code
        await hub.send({"type": "analysis", "id": mid, "heard": r.heard, "language": r.language,
                        "language_code": r.language_code, "flag": r.flag, "translation": r.translation,
                        "meaning": "", "tone": "", "ai_ms": int((time.perf_counter() - t0) * 1000),
                        "detail": f"stt {r.stt_ms} + mt {r.mt_ms}ms", "replies_pending": brain is not None})
        if brain is not None:
            contents = brain.build(transcript=r.heard, stt_language=r.language)
            brain.history.append(f"THEM ({r.language}): {r.heard}  [= {r.translation}]")
            await send_replies(mid, contents, t0)

    async def handle_cloud(seg) -> None:
        mid = seg.seg_id
        t0 = time.perf_counter()
        if stt is not None:
            tr = await asyncio.to_thread(stt.transcribe, seg.wav_bytes)
            if tr is None:
                return
            await hub.send({"type": "heard", "id": mid, "text": tr.text, "stt_lang": tr.language})
            contents = brain.build(transcript=tr.text, stt_language=tr.language)
        else:
            await hub.send({"type": "heard", "id": mid, "text": f"({seg.duration:.1f}s of speech)", "stt_lang": ""})
            contents = brain.build(wav_bytes=seg.wav_bytes)

        # Both calls start now; the translation (small output) usually lands well before the replies.
        u_task = asyncio.create_task(asyncio.to_thread(brain.understand, contents))
        r_task = asyncio.create_task(send_replies(mid, contents, t0))
        u = await u_task
        if u is None or not u.is_speech:
            r_task.cancel()
            await hub.send({"type": "drop", "id": mid} if u else
                           {"type": "error", "id": mid, "message": "AI returned nothing for this line."})
            return
        state["last_lang"] = u.language
        await hub.send({"type": "analysis", "id": mid, **u.model_dump(), "replies_pending": True,
                        "ai_ms": int((time.perf_counter() - t0) * 1000)})
        await r_task

    async def handle_segment(seg) -> None:
        try:
            await (handle_local(seg) if local else handle_cloud(seg))
        except asyncio.CancelledError:
            pass
        except Exception as e:  # keep the pipeline alive no matter what
            traceback.print_exc()
            await hub.send({"type": "error", "id": seg.seg_id, "message": f"{type(e).__name__}: {e}"})

    async def pump() -> None:
        while True:
            seg = await asyncio.to_thread(capture.segments.get)
            if state["ready"]:
                asyncio.create_task(handle_segment(seg))  # overlapping speakers run in parallel

    def latest_partial():
        seg = capture.partials.get()
        while True:  # only the newest snapshot matters
            try:
                seg = capture.partials.get_nowait()
            except Exception:
                return seg

    async def partial_pump() -> None:
        """Live text while someone is still talking (local engine only)."""
        while True:
            seg = await asyncio.to_thread(latest_partial)
            if not state["ready"] or seg.seg_id in finalized:
                continue
            try:
                r = await asyncio.to_thread(engine.process, seg.samples, False)
            except Exception:
                traceback.print_exc()
                continue
            if r is not None and seg.seg_id not in finalized:
                await hub.send({"type": "partial", "id": seg.seg_id, "heard": r.heard, "translation": r.translation,
                                "language": r.language, "flag": r.flag})

    async def meter() -> None:
        while True:
            if hub.clients:
                await hub.send({"type": "level", "level": round(capture.level, 3),
                                "paused": capture.paused, "device": capture.device_name})
            await asyncio.sleep(0.1)

    async def warm_local() -> None:
        await hub.send({"type": "status", "text": "warming up local models on " + engine.device + "…"})
        t = time.perf_counter()
        await asyncio.to_thread(engine.warm_up)
        state["ready"] = True
        await hub.send({"type": "status", "text": f"local models ready ({time.perf_counter() - t:.0f}s)"})

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        capture.start()
        tasks = [asyncio.create_task(pump()), asyncio.create_task(meter())]
        if brain is not None:
            tasks.append(asyncio.create_task(asyncio.to_thread(brain.warm_up)))
        if local:
            tasks += [asyncio.create_task(warm_local()), asyncio.create_task(partial_pump())]
        yield
        capture.stop()
        for t in tasks:
            t.cancel()

    app = FastAPI(lifespan=lifespan)

    @app.get("/")
    async def index():
        return FileResponse(UI_FILE)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        hub.clients.add(ws)
        await ws.send_json({"type": "hello", "user_language": user_language, "engine": engine_kind,
                            "replies": brain is not None, "ready": state["ready"]})
        try:
            while True:
                msg = await ws.receive_json()
                kind = msg.get("type")
                if kind == "pause":
                    capture.set_paused(bool(msg.get("paused")))
                elif kind == "used_reply" and brain is not None:
                    brain.note_my_reply(msg.get("text", ""))
                elif kind == "compose":
                    await compose(ws, msg.get("text", ""))
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(ws)

    async def compose(ws: WebSocket, text: str) -> None:
        # "french: nice shot" forces a language; otherwise use whoever spoke last.
        m = re.match(r"^\s*([A-Za-z][A-Za-z ()-]{1,30}):\s*(.+)$", text)
        target = state["last_lang"] or os.getenv("SOURCE_LANGUAGE") or None
        if m:
            target, text = m.group(1).strip(), m.group(2)
        if not target:
            await ws.send_json({"type": "composed", "language": "?", "romanized": "",
                                "text": "No one has spoken yet. Prefix a language, e.g. 'french: nice shot'"})
            return
        try:
            if brain is not None:
                r = await asyncio.to_thread(brain.compose, text, target)
                out = r.model_dump() if r else {"text": "(declined)", "romanized": ""}
            else:
                from .local_engine import to_code

                tgt = to_code(target)
                out = {"text": await asyncio.to_thread(engine.translate, text, engine.target_code, True, tgt)
                       if tgt else f"(unknown language: {target})", "romanized": ""}
            await ws.send_json({"type": "composed", "language": target, **out})
        except Exception as e:
            await ws.send_json({"type": "error", "message": f"{type(e).__name__}: {e}"})

    return app

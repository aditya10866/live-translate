"""Glue: capture -> Gemini (optionally Groq STT first), pushed to the UI over a websocket."""

from __future__ import annotations

import asyncio
import itertools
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
    ids = itertools.count(1)

    device = os.getenv("AUDIO_DEVICE")
    capture = SpeechCapture(
        device=int(device) if device not in (None, "") else None,
        silence_ms=int(os.getenv("SILENCE_MS", "700")),
        max_seconds=float(os.getenv("MAX_SEGMENT_SECONDS", "20")),
        sensitivity=float(os.getenv("VAD_SENSITIVITY", "3.0")),
    )
    brain = Brain(
        model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        reply_model=os.getenv("GEMINI_REPLY_MODEL") or None,
        user_language=os.getenv("USER_LANGUAGE", "English"),
        thinking_level=os.getenv("GEMINI_THINKING", "minimal"),
        game=os.getenv("GAME", ""),
        expected_languages=os.getenv("EXPECTED_LANGUAGES", ""),
    )
    # Default: Gemini listens to the audio itself. Optional: a separate STT (Groq Whisper) first.
    stt = None
    if os.getenv("STT_PROVIDER", "gemini").lower() == "groq":
        from .stt import SpeechToText

        stt = SpeechToText(model=os.getenv("STT_MODEL", "whisper-large-v3-turbo"))
    state = {"last_lang": None}

    async def handle_segment(seg) -> None:
        mid = next(ids)
        t0 = time.perf_counter()
        ms = lambda: int((time.perf_counter() - t0) * 1000)  # noqa: E731
        try:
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
            r_task = asyncio.create_task(asyncio.to_thread(brain.suggest, contents))

            u = await u_task
            if u is None or not u.is_speech:
                r_task.cancel()
                await hub.send({"type": "drop", "id": mid} if u else
                               {"type": "error", "id": mid, "message": "AI returned nothing for this line."})
                return
            state["last_lang"] = u.language
            await hub.send({"type": "analysis", "id": mid, **u.model_dump(), "ai_ms": ms()})

            replies = await r_task
            await hub.send({"type": "replies", "id": mid, "replies": [r.model_dump() for r in replies],
                            "reply_ms": ms()})
        except Exception as e:  # keep the pipeline alive no matter what
            traceback.print_exc()
            await hub.send({"type": "error", "id": mid, "message": f"{type(e).__name__}: {e}"})

    async def pump() -> None:
        while True:
            seg = await asyncio.to_thread(capture.segments.get)
            asyncio.create_task(handle_segment(seg))  # overlapping speakers run in parallel

    async def meter() -> None:
        while True:
            if hub.clients:
                await hub.send({"type": "level", "level": round(capture.level, 3),
                                "paused": capture.paused, "device": capture.device_name})
            await asyncio.sleep(0.1)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        capture.start()
        asyncio.create_task(asyncio.to_thread(brain.warm_up))
        tasks = [asyncio.create_task(pump()), asyncio.create_task(meter())]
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
        await ws.send_json({"type": "hello", "user_language": brain.user_language,
                            "model": brain.model})
        try:
            while True:
                msg = await ws.receive_json()
                kind = msg.get("type")
                if kind == "pause":
                    capture.set_paused(bool(msg.get("paused")))
                elif kind == "used_reply":
                    brain.note_my_reply(msg.get("text", ""))
                elif kind == "compose":
                    text = msg.get("text", "")
                    # "french: nice shot" forces a language; otherwise use whoever spoke last.
                    m = re.match(r"^\s*([A-Za-z][A-Za-z ()-]{1,30}):\s*(.+)$", text)
                    target = state["last_lang"]
                    if m:
                        target, text = m.group(1).strip(), m.group(2)
                    if not target:
                        await ws.send_json({"type": "composed", "language": "?", "romanized": "",
                                            "text": "No one has spoken yet. Prefix a language, e.g. 'french: nice shot'"})
                        continue
                    try:
                        r = await asyncio.to_thread(brain.compose, text, target)
                        await ws.send_json({"type": "composed", "language": target,
                                            **(r.model_dump() if r else {"text": "(declined)", "romanized": ""})})
                    except Exception as e:
                        await ws.send_json({"type": "error", "message": f"{type(e).__name__}: {e}"})
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(ws)

    return app

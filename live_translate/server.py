"""Glue: capture -> STT -> Claude, pushed to the UI over a websocket."""

from __future__ import annotations

import asyncio
import itertools
import os
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from .audio import SpeechCapture
from .brain import Brain
from .stt import SpeechToText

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
        silence_ms=int(os.getenv("SILENCE_MS", "600")),
        sensitivity=float(os.getenv("VAD_SENSITIVITY", "3.0")),
    )
    stt = SpeechToText(model=os.getenv("STT_MODEL", "whisper-large-v3-turbo"))
    brain = Brain(
        model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        user_language=os.getenv("USER_LANGUAGE", "English"),
        fast_mode=os.getenv("FAST_MODE", "1") not in ("0", "false", "False"),
        effort=os.getenv("CLAUDE_EFFORT", "low"),
    )
    state = {"last_lang": "English"}

    async def handle_segment(seg) -> None:
        mid = next(ids)
        t0 = time.perf_counter()
        try:
            tr = await asyncio.to_thread(stt.transcribe, seg.wav_bytes)
            if tr is None:
                return
            t_stt = time.perf_counter() - t0
            await hub.send({"type": "heard", "id": mid, "text": tr.text, "stt_lang": tr.language,
                            "stt_ms": int(t_stt * 1000), "at": seg.started_at})
            a = await asyncio.to_thread(brain.analyze, tr.text, tr.language)
            if a is None:
                await hub.send({"type": "error", "id": mid, "message": "AI declined or returned nothing for this line."})
                return
            state["last_lang"] = a.language
            await hub.send({"type": "analysis", "id": mid, **a.model_dump(),
                            "ai_ms": int((time.perf_counter() - t0 - t_stt) * 1000),
                            "fast": brain.fast_mode})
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
                            "model": brain.model, "fast": brain.fast_mode})
        try:
            while True:
                msg = await ws.receive_json()
                kind = msg.get("type")
                if kind == "pause":
                    capture.set_paused(bool(msg.get("paused")))
                elif kind == "used_reply":
                    brain.note_my_reply(msg.get("text", ""))
                elif kind == "compose":
                    target = msg.get("language") or state["last_lang"]
                    try:
                        r = await asyncio.to_thread(brain.compose, msg.get("text", ""), target)
                        await ws.send_json({"type": "composed", "language": target,
                                            **(r.model_dump() if r else {"text": "(declined)", "romanized": ""})})
                    except Exception as e:
                        await ws.send_json({"type": "error", "message": f"{type(e).__name__}: {e}"})
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(ws)

    return app

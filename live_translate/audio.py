"""Audio capture: records what your PC is playing (WASAPI loopback) or a mic,
and cuts it into speech segments with a lightweight energy-based VAD."""

from __future__ import annotations

import io
import queue
import threading
import time
import wave
from dataclasses import dataclass

import numpy as np
import pyaudiowpatch as pyaudio

TARGET_RATE = 16_000  # Whisper's native rate; keeps uploads tiny and fast


@dataclass
class Segment:
    wav_bytes: bytes
    duration: float
    started_at: float


def list_devices() -> list[dict]:
    """Return input + loopback devices as dicts (index, name, loopback)."""
    pa = pyaudio.PyAudio()
    out = []
    try:
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d.get("maxInputChannels", 0) > 0:
                out.append(
                    {
                        "index": i,
                        "name": d["name"],
                        "loopback": bool(d.get("isLoopbackDevice", False)),
                        "rate": int(d["defaultSampleRate"]),
                    }
                )
    finally:
        pa.terminate()
    return out


def _default_loopback(pa: pyaudio.PyAudio) -> dict:
    """Loopback twin of the current default speakers/headphones."""
    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for lb in pa.get_loopback_device_info_generator():
        if speakers["name"] in lb["name"]:
            return lb
    raise RuntimeError(
        "No loopback device found for your default output. "
        "Run `python -m live_translate --list-devices` and set AUDIO_DEVICE."
    )


def _to_mono_16k(raw: bytes, channels: int, rate: int) -> np.ndarray:
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    if rate != TARGET_RATE and len(x):
        n = int(len(x) * TARGET_RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return x.astype(np.float32)


def _encode_wav(x: np.ndarray) -> bytes:
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TARGET_RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class SpeechCapture:
    """Background thread that pushes finished speech Segments onto a queue.

    VAD: a frame is 'speech' when its RMS clears an adaptive noise floor.
    A segment ends after `silence_ms` of quiet or `max_seconds` of audio.
    """

    FRAME_MS = 30

    def __init__(
        self,
        device: int | None = None,
        silence_ms: int = 600,
        min_speech_ms: int = 350,
        max_seconds: float = 12.0,
        sensitivity: float = 3.0,
    ):
        self.device = device
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_seconds = max_seconds
        self.sensitivity = sensitivity
        self.segments: "queue.Queue[Segment]" = queue.Queue()
        self.level = 0.0  # 0..1, for the UI meter
        self.device_name = ""
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- control ----------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="capture")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def set_paused(self, paused: bool) -> None:
        (self._paused.set if paused else self._paused.clear)()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    # -- loop -------------------------------------------------------------
    def _run(self) -> None:
        pa = pyaudio.PyAudio()
        try:
            info = (
                pa.get_device_info_by_index(self.device)
                if self.device is not None
                else _default_loopback(pa)
            )
            self.device_name = info["name"]
            rate = int(info["defaultSampleRate"])
            channels = max(1, min(2, int(info["maxInputChannels"])))
            frames_per_buffer = int(rate * self.FRAME_MS / 1000)
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=channels,
                rate=rate,
                input=True,
                input_device_index=info["index"],
                frames_per_buffer=frames_per_buffer,
            )
            self._loop(stream, frames_per_buffer, channels, rate)
            stream.stop_stream()
            stream.close()
        finally:
            pa.terminate()

    def _loop(self, stream, fpb: int, channels: int, rate: int) -> None:
        noise_floor = 0.004
        speech: list[np.ndarray] = []
        preroll: list[np.ndarray] = []  # keep ~300ms before speech starts
        silent_frames = 0
        speech_frames = 0
        seg_start = 0.0
        silence_limit = self.silence_ms // self.FRAME_MS
        min_frames = self.min_speech_ms // self.FRAME_MS
        max_frames = int(self.max_seconds * 1000 / self.FRAME_MS)

        while not self._stop.is_set():
            raw = stream.read(fpb, exception_on_overflow=False)
            frame = _to_mono_16k(raw, channels, rate)
            rms = float(np.sqrt(np.mean(frame**2))) if len(frame) else 0.0
            self.level = min(1.0, rms * 12)

            if self._paused.is_set():
                speech.clear()
                continue

            is_speech = rms > max(0.006, noise_floor * self.sensitivity)
            if not speech:
                # slowly track background noise while idle
                noise_floor = 0.98 * noise_floor + 0.02 * rms
                preroll.append(frame)
                preroll = preroll[-10:]
                if is_speech:
                    speech = preroll + []
                    preroll = []
                    seg_start = time.time()
                    silent_frames = 0
                    speech_frames = 1
                continue

            speech.append(frame)
            if is_speech:
                speech_frames += 1
                silent_frames = 0
            else:
                silent_frames += 1

            if silent_frames >= silence_limit or len(speech) >= max_frames:
                if speech_frames >= min_frames:
                    audio = np.concatenate(speech)
                    self.segments.put(
                        Segment(
                            wav_bytes=_encode_wav(audio),
                            duration=len(audio) / TARGET_RATE,
                            started_at=seg_start,
                        )
                    )
                speech = []
                speech_frames = 0
                silent_frames = 0

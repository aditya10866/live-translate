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

TARGET_RATE = 16_000  # what speech models actually use; keeps uploads small


@dataclass
class Segment:
    wav_bytes: bytes
    duration: float
    started_at: float
    seg_id: int = 0
    final: bool = True  # False = in-progress snapshot while the person is still talking
    samples: np.ndarray | None = None  # cleaned 16 kHz float32 audio (for local models)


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


def _to_mono(raw: bytes, channels: int) -> np.ndarray:
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    return x


def prepare_speech(x: np.ndarray, rate: int) -> np.ndarray:
    """Turn a raw segment into clean 16 kHz speech for the model.

    One FFT pass does all of it:
      * band-limited resample (no aliasing: noise above 8 kHz is removed, not folded into the voice band)
      * high-pass at 80 Hz (drops rumble, explosions' low end, DC offset)
    then volume is normalised so quiet teammates are as clear as loud ones.
    """
    if len(x) == 0:
        return x
    n_out = int(round(len(x) * TARGET_RATE / rate))
    spec = np.fft.rfft(x)
    keep = n_out // 2 + 1
    spec = spec[:keep] if len(spec) >= keep else np.pad(spec, (0, keep - len(spec)))
    freqs = np.fft.rfftfreq(len(x), 1 / rate)[: len(spec)]
    spec[freqs < 80] = 0
    # taper 7.6-8 kHz so the cutoff does not ring
    edge = freqs > 7600
    spec[edge] *= np.linspace(1, 0, edge.sum()) if edge.any() else 1
    y = np.fft.irfft(spec, n_out) * (n_out / len(x))

    rms = float(np.sqrt(np.mean(y**2))) or 1e-9
    y = y * min(0.1 / rms, 30.0)  # target ~-20 dBFS, at most +30 dB of gain
    peak = float(np.max(np.abs(y))) or 1e-9
    if peak > 0.97:
        y = y * (0.97 / peak)
    return y.astype(np.float32)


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

    VAD with hysteresis: speech must clear a higher bar to START a segment,
    but only a lower bar to CONTINUE one, so soft word endings and short
    breaths inside a long sentence don't chop it into pieces.
    A segment ends after `silence_ms` of quiet or `max_seconds` of audio.
    """

    FRAME_MS = 30

    def __init__(
        self,
        device: int | None = None,
        silence_ms: int = 700,
        min_speech_ms: int = 300,
        max_seconds: float = 20.0,
        sensitivity: float = 3.0,
        partial_ms: int = 0,
    ):
        self.device = device
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_seconds = max_seconds
        self.sensitivity = sensitivity
        self.partial_ms = partial_ms  # >0: also emit in-progress snapshots this often
        self.segments: "queue.Queue[Segment]" = queue.Queue()
        self.partials: "queue.Queue[Segment]" = queue.Queue()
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

    def _emit(self, frames: list[np.ndarray], rate: int, started: float, seg_id: int, final: bool = True) -> None:
        audio = prepare_speech(np.concatenate(frames), rate)
        if not final:
            # Snapshots only need raw samples; latest one wins, so drop stale ones still queued.
            self.partials.put(Segment(b"", len(audio) / TARGET_RATE, started, seg_id, False, audio))
            return
        self.segments.put(Segment(_encode_wav(audio), len(audio) / TARGET_RATE, started, seg_id, True, audio))

    def _loop(self, stream, fpb: int, channels: int, rate: int) -> None:
        noise_floor = 0.004
        speech: list[np.ndarray] = []
        preroll: list[np.ndarray] = []  # keep ~450ms before speech starts (first syllable)
        silent_frames = 0
        speech_frames = 0
        seg_start = 0.0
        silence_limit = self.silence_ms // self.FRAME_MS
        min_frames = self.min_speech_ms // self.FRAME_MS
        max_frames = int(self.max_seconds * 1000 / self.FRAME_MS)
        partial_frames = self.partial_ms // self.FRAME_MS if self.partial_ms else 0
        since_partial = 0
        seg_id = 0

        while not self._stop.is_set():
            raw = stream.read(fpb, exception_on_overflow=False)
            frame = _to_mono(raw, channels)
            rms = float(np.sqrt(np.mean(frame**2))) if len(frame) else 0.0
            self.level = min(1.0, rms * 12)

            if self._paused.is_set():
                speech.clear()
                continue

            start_bar = max(0.006, noise_floor * self.sensitivity)
            keep_bar = start_bar * 0.55
            if not speech:
                noise_floor = 0.98 * noise_floor + 0.02 * rms  # track background noise while idle
                preroll.append(frame)
                preroll = preroll[-15:]
                if rms > start_bar:
                    speech, preroll = preroll, []
                    seg_start = time.time()
                    seg_id += 1
                    since_partial = 0
                    silent_frames = 0
                    speech_frames = 1
                continue

            speech.append(frame)
            if rms > keep_bar:
                speech_frames += 1
                silent_frames = 0
            else:
                silent_frames += 1

            since_partial += 1
            if (partial_frames and since_partial >= partial_frames and speech_frames >= min_frames
                    and silent_frames < silence_limit):
                since_partial = 0
                self._emit(speech, rate, seg_start, seg_id, final=False)

            if silent_frames >= silence_limit:
                if speech_frames >= min_frames:
                    # trim most of the trailing silence; keep ~150ms
                    self._emit(speech[: len(speech) - max(0, silent_frames - 5)], rate, seg_start, seg_id)
                speech, speech_frames, silent_frames = [], 0, 0
            elif len(speech) >= max_frames:
                # Very long monologue: cut at the quietest recent frame, carry the rest over.
                tail = speech[-40:]
                cut = len(speech) - len(tail) + int(np.argmin([np.mean(f**2) for f in tail]))
                self._emit(speech[:cut], rate, seg_start, seg_id)
                speech = speech[cut:]
                seg_start = time.time()
                seg_id += 1
                since_partial = 0

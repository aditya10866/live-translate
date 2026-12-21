"""Speech-to-text with language auto-detection (Groq-hosted Whisper, ~0.2-0.5s per clip)."""

from __future__ import annotations

from dataclasses import dataclass

from groq import Groq

# Whisper's classic "hallucinations" on near-silence / game noise.
_JUNK = {
    "", "you", "thank you.", "thank you", "thanks for watching!", "thanks for watching.",
    "bye.", "bye", ".", "...", "okay.", "uh", "um", "hmm", "subtitles by the amara.org community",
}


@dataclass
class Transcript:
    text: str
    language: str  # Whisper's language name, e.g. "spanish"
    duration: float


class SpeechToText:
    def __init__(self, model: str = "whisper-large-v3-turbo", api_key: str | None = None):
        self.client = Groq(api_key=api_key)
        self.model = model

    def transcribe(self, wav_bytes: bytes, prompt: str | None = None) -> Transcript | None:
        resp = self.client.audio.transcriptions.create(
            model=self.model,
            file=("speech.wav", wav_bytes),
            response_format="verbose_json",
            temperature=0.0,
            # A short gaming-flavoured prompt nudges Whisper toward slang/callouts.
            prompt=prompt or "Voice chat in an online video game.",
        )
        data = resp if isinstance(resp, dict) else resp.model_dump()
        text = (data.get("text") or "").strip()
        segs = data.get("segments") or []
        if segs:
            # Drop segments Whisper itself thinks are not speech.
            kept = [s for s in segs if s.get("no_speech_prob", 0) < 0.6 and s.get("avg_logprob", 0) > -1.2]
            text = " ".join((s.get("text") or "").strip() for s in kept).strip()
        if text.lower().strip() in _JUNK or len(text) < 2:
            return None
        return Transcript(
            text=text,
            language=(data.get("language") or "unknown").strip(),
            duration=float(data.get("duration") or 0.0),
        )

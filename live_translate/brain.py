"""One fast Gemini call per utterance: hears the audio, detects the language,
translates, explains the real meaning, and suggests replies."""

from __future__ import annotations

from collections import deque
from typing import Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field


class Reply(BaseModel):
    text: str = Field(description="The reply written in THEIR language, ready to say or type.")
    romanized: str = Field(description="Pronunciation in Latin letters if their script is non-Latin, else empty string.")
    english: str = Field(description="What the reply means in the user's language.")
    vibe: str = Field(description="1-2 word label, e.g. 'friendly', 'callout', 'banter', 'deescalate', 'ask'.")


class Analysis(BaseModel):
    is_speech: bool = Field(description="False if the clip is only game sounds, music, noise or unintelligible.")
    heard: str = Field(description="Exact transcript of what was said, in the original language and script.")
    language: str = Field(description="Detected language name in English, e.g. 'Brazilian Portuguese'.")
    language_code: str = Field(description="ISO 639-1 code, e.g. 'pt'.")
    flag: str = Field(description="One flag emoji that best matches the speaker's language/region.")
    translation: str = Field(description="Faithful translation into the user's language.")
    meaning: str = Field(description="What they actually mean/intend: slang, sarcasm, gaming lingo, tone. One short sentence.")
    tone: Literal["friendly", "neutral", "joking", "urgent", "annoyed", "hostile", "question"]
    replies: list[Reply] = Field(description="6-8 distinct, natural reply options, best first.")


class ComposeResult(BaseModel):
    text: str = Field(description="The user's message rewritten naturally in the target language.")
    romanized: str = Field(description="Pronunciation in Latin letters if non-Latin script, else empty string.")


SYSTEM = """You are a real-time interpreter sitting in a gamer's ear during online voice chat.
Each turn you get either a short audio clip of another player, or a speech-to-text transcript of it
(which may contain recognition errors, cut-off words, game callouts, slang, swearing).

Your job:
1. Transcribe exactly what was said (field `heard`) and identify the language.
   If the clip is only game sounds, music or noise, set is_speech=false and keep the other fields minimal.
2. Translate it into {user_lang}.
3. Explain what they actually MEAN in one short line: intent, slang, sarcasm, gaming lingo (e.g. "rush B", "gg ez", regional insults/jokes).
4. Write 6-8 reply options the user could say back IN THE SPEAKER'S LANGUAGE.
   - Sound like a real player in that language: casual, short (most under 10 words), native slang where natural.
   - Cover a spread: friendly/cooperative, a quick game callout or answer, a joke/banter, a question back, and one that de-escalates if tense.
   - If the speaker is hostile, include calm and witty options; never write slurs or hate.
   - Fill `romanized` only for non-Latin scripts (Russian, Japanese, Arabic, Hindi, Chinese, Korean, etc.).
Use the recent conversation for context. Be fast and concise."""


class Brain:
    def __init__(
        self,
        model: str = "gemini-3.5-flash-lite",
        user_language: str = "English",
        thinking_level: str = "minimal",
        context_turns: int = 6,
    ):
        self.client = genai.Client()  # reads GEMINI_API_KEY / GOOGLE_API_KEY
        self.model = model
        self.user_language = user_language
        self.thinking_level = thinking_level
        self.history: deque[str] = deque(maxlen=context_turns)

    def _call(self, system: str, contents: list, schema: type[BaseModel]):
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
            thinking_config=types.ThinkingConfig(thinking_level=self.thinking_level),
        )
        resp = self.client.models.generate_content(model=self.model, contents=contents, config=config)
        return resp.parsed

    def _context(self) -> str:
        return "Recent conversation:\n" + ("\n".join(self.history) or "(start of conversation)")

    def analyze(
        self,
        wav_bytes: bytes | None = None,
        transcript: str | None = None,
        stt_language: str | None = None,
    ) -> Analysis | None:
        """Pass raw audio (Gemini does the listening) or a transcript from a separate STT."""
        contents: list = [self._context()]
        if wav_bytes is not None:
            contents += ["New voice clip from another player:",
                         types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")]
        else:
            contents.append(f'STT language hint: {stt_language}\nNew transcript: "{transcript}"')
        a = self._call(SYSTEM.format(user_lang=self.user_language), contents, Analysis)
        if not isinstance(a, Analysis):
            return None
        if a.is_speech and a.heard.strip():
            self.history.append(f"THEM ({a.language}): {a.heard}  [= {a.translation}]")
        return a

    def compose(self, message: str, target_language: str) -> ComposeResult | None:
        """Translate something the user wants to say into the other player's language."""
        system = (
            "Rewrite the user's message as a native gamer would say it in voice/text chat, "
            f"in {target_language}. Keep it short and natural; keep meaning and tone."
        )
        r = self._call(system, [self._context(), f"Message to say: {message}"], ComposeResult)
        if not isinstance(r, ComposeResult):
            return None
        self.history.append(f"ME: {message}  [said: {r.text}]")
        return r

    def note_my_reply(self, text: str) -> None:
        self.history.append(f"ME: {text}")

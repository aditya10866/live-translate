"""One fast Claude call per utterance: translation, real meaning, and reply options."""

from __future__ import annotations

from collections import deque
from typing import Literal

import anthropic
from pydantic import BaseModel, Field


class Reply(BaseModel):
    text: str = Field(description="The reply written in THEIR language, ready to say or type.")
    romanized: str = Field(description="Pronunciation in Latin letters if their script is non-Latin, else empty string.")
    english: str = Field(description="What the reply means in the user's language.")
    vibe: str = Field(description="1-2 word label, e.g. 'friendly', 'callout', 'banter', 'deescalate', 'ask'.")


class Analysis(BaseModel):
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
Each turn you get a speech-to-text transcript (may contain recognition errors, cut-off words, game callouts, slang, swearing).

Your job:
1. Identify the language (the STT hint may be wrong for short clips; trust the text).
2. Translate it into {user_lang}.
3. Explain what they actually MEAN in one short line: intent, slang, sarcasm, gaming lingo (e.g. "rush B", "gg ez", regional insults/jokes).
4. Write 6-8 reply options the user could say back IN THE SPEAKER'S LANGUAGE.
   - Sound like a real player in that language: casual, short (most under 10 words), native slang where natural.
   - Cover a spread: friendly/cooperative, a quick game callout or answer, a joke/banter, a question back, and one that de-escalates if tense.
   - If the speaker is hostile, include calm and witty options; never write slurs or hate.
   - Fill `romanized` only for non-Latin scripts (Russian, Japanese, Arabic, Hindi, Chinese, Korean, etc.).
If the transcript is noise or meaningless, still fill every field: translation "(unclear)", and generic replies like "Sorry, can you repeat that?" in the most likely language.
Use the recent conversation for context. Be fast and concise."""


class Brain:
    def __init__(
        self,
        model: str = "claude-opus-5-5",
        user_language: str = "English",
        fast_mode: bool = True,
        effort: str = "low",
        context_turns: int = 6,
    ):
        self.client = anthropic.Anthropic()
        self.model = model
        self.user_language = user_language
        self.fast_mode = fast_mode
        self.effort = effort
        self.history: deque[str] = deque(maxlen=context_turns)

    def _call(self, system: str, user: str, schema: type[BaseModel], max_tokens: int):
        kwargs = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
            output_config={"effort": self.effort},
            # Server-side fallback if a safety classifier declines (game trash talk can trip it).
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if self.fast_mode:
            try:
                return self.client.beta.messages.parse(speed="fast", **kwargs)
            except (anthropic.RateLimitError, anthropic.BadRequestError, anthropic.PermissionDeniedError):
                # Fast mode rate-limited or unavailable on this account -> standard speed.
                self.fast_mode = False
        return self.client.beta.messages.parse(**kwargs)

    def analyze(self, transcript: str, stt_language: str) -> Analysis | None:
        ctx = "\n".join(self.history) or "(start of conversation)"
        user = (
            f"Recent conversation:\n{ctx}\n\n"
            f"STT language hint: {stt_language}\n"
            f"New transcript: \"{transcript}\""
        )
        resp = self._call(SYSTEM.format(user_lang=self.user_language), user, Analysis, 4000)
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            return None
        a: Analysis = resp.parsed_output
        self.history.append(f"THEM ({a.language}): {transcript}  [= {a.translation}]")
        return a

    def compose(self, message: str, target_language: str) -> ComposeResult | None:
        """Translate something the user wants to say into the other player's language."""
        system = (
            "Rewrite the user's message as a native gamer would say it in voice/text chat, "
            f"in {target_language}. Keep it short and natural; keep meaning and tone."
        )
        ctx = "\n".join(self.history)
        user = f"Recent conversation:\n{ctx}\n\nMessage to say: {message}" if ctx else f"Message to say: {message}"
        resp = self._call(system, user, ComposeResult, 1000)
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            return None
        self.history.append(f"ME: {message}  [said: {resp.parsed_output.text}]")
        return resp.parsed_output

    def note_my_reply(self, text: str) -> None:
        self.history.append(f"ME: {text}")

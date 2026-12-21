"""Gemini, in two parallel calls per utterance so the translation lands first:

  understand(): audio -> exact transcript, language, translation, meaning   (small output = fast)
  suggest():    audio -> 6-8 replies in the speaker's language              (runs at the same time)
"""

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


class Understanding(BaseModel):
    heard: str = Field(description="Verbatim transcript in the original language and script. Mark words you cannot make out as (?).")
    is_speech: bool = Field(description="False if the clip is only game sounds, music, noise or unintelligible.")
    language: str = Field(description="Detected language name in English, e.g. 'Brazilian Portuguese'.")
    language_code: str = Field(description="ISO 639-1 code, e.g. 'pt'.")
    flag: str = Field(description="One flag emoji that best matches the speaker's language/region.")
    translation: str = Field(description="Faithful, complete translation into the user's language.")
    meaning: str = Field(description="What they actually mean/intend: slang, sarcasm, gaming lingo, tone. One short sentence, or empty if obvious.")
    tone: Literal["friendly", "neutral", "joking", "urgent", "annoyed", "hostile", "question"]


class Suggestions(BaseModel):
    replies: list[Reply] = Field(description="6-8 distinct, natural reply options, best first.")


class ComposeResult(BaseModel):
    text: str = Field(description="The user's message rewritten naturally in the target language.")
    romanized: str = Field(description="Pronunciation in Latin letters if non-Latin script, else empty string.")


LISTEN_RULES = """You are listening to online multiplayer voice chat{game}. Audio is often compressed, noisy, quiet,
accented, fast, overlapping with gunfire/music, or cut off mid-word.
- Transcribe what is ACTUALLY said, word for word, in the original script. Don't summarise, don't "fix" grammar,
  don't invent words to make it sound complete. If a word is unclear write (?) for it.
- Expect gamer speech: callouts, map/site names, agent/champion/weapon names, numbers ("one HP", "two B"),
  slang, swearing, English words mixed into other languages (code-switching is normal).
- The clip may continue the previous line (long sentences can be split). Use the recent conversation to resolve it.{langs}"""

UNDERSTAND = """{rules}

Then translate it into {user_lang} completely (every clause, not a summary), and in `meaning` explain the
real intent only when it isn't obvious (slang, sarcasm, regional insults/jokes, game jargon)."""

SUGGEST = """{rules}

Write 6-8 reply options the user could say back IN THE SPEAKER'S LANGUAGE (the user's language is {user_lang}).
- Sound like a real player in that language: casual, short (most under 10 words), native slang where natural.
- Cover a spread: friendly/cooperative, a quick game callout or answer, a joke/banter, a question back,
  and one that de-escalates if tense. If they're hostile, include calm and witty options; never slurs or hate.
- Fill `romanized` only for non-Latin scripts (Russian, Japanese, Arabic, Hindi, Chinese, Korean, etc.).
- `english` is the meaning in {user_lang}."""


class Brain:
    def __init__(
        self,
        model: str = "gemini-3.5-flash-lite",
        reply_model: str | None = None,
        user_language: str = "English",
        thinking_level: str = "minimal",
        game: str = "",
        expected_languages: str = "",
        context_turns: int = 8,
    ):
        self.client = genai.Client()  # reads GEMINI_API_KEY / GOOGLE_API_KEY
        self.model = model
        self.reply_model = reply_model or model
        self.user_language = user_language
        self.thinking_level = thinking_level
        self.history: deque[str] = deque(maxlen=context_turns)
        rules = LISTEN_RULES.format(
            game=f" while playing {game}" if game else "",
            langs=(f"\n- Players here usually speak: {expected_languages}. Prefer these when the language is ambiguous."
                   if expected_languages else ""),
        )
        self.sys_understand = UNDERSTAND.format(rules=rules, user_lang=user_language)
        self.sys_suggest = SUGGEST.format(rules=rules, user_lang=user_language)

    def _call(self, model: str, system: str, contents: list, schema: type[BaseModel]):
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
            thinking_config=types.ThinkingConfig(thinking_level=self.thinking_level),
        )
        resp = self.client.models.generate_content(model=model, contents=contents, config=config)
        return resp.parsed

    def warm_up(self) -> None:
        """Open the HTTPS connection early so the first real line isn't slower."""
        try:
            self.client.models.generate_content(
                model=self.model, contents="ok",
                config=types.GenerateContentConfig(max_output_tokens=1,
                                                   thinking_config=types.ThinkingConfig(thinking_level=self.thinking_level)))
        except Exception:
            pass

    def build(self, wav_bytes: bytes | None = None, transcript: str | None = None, stt_language: str | None = None) -> list:
        """Snapshot the request once so both parallel calls see the same context."""
        ctx = "Recent conversation:\n" + ("\n".join(self.history) or "(start of conversation)")
        if wav_bytes is not None:
            return [ctx, "New voice clip from another player:",
                    types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")]
        return [ctx, f'Speech-to-text of the new line (language hint: {stt_language}): "{transcript}"']

    def understand(self, contents: list) -> Understanding | None:
        u = self._call(self.model, self.sys_understand, contents, Understanding)
        if not isinstance(u, Understanding):
            return None
        if u.is_speech and u.heard.strip():
            self.history.append(f"THEM ({u.language}): {u.heard}  [= {u.translation}]")
        return u

    def suggest(self, contents: list) -> list[Reply]:
        s = self._call(self.reply_model, self.sys_suggest, contents, Suggestions)
        return s.replies if isinstance(s, Suggestions) else []

    def compose(self, message: str, target_language: str) -> ComposeResult | None:
        """Translate something the user wants to say into the other player's language."""
        system = (
            "Rewrite the user's message as a native gamer would say it in voice/text chat, "
            f"in {target_language}. Keep it short and natural; keep meaning and tone."
        )
        ctx = "Recent conversation:\n" + "\n".join(self.history)
        r = self._call(self.model, system, [ctx, f"Message to say: {message}"], ComposeResult)
        if not isinstance(r, ComposeResult):
            return None
        self.history.append(f"ME: {message}  [said: {r.text}]")
        return r

    def note_my_reply(self, text: str) -> None:
        self.history.append(f"ME: {text}")

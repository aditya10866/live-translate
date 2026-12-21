# Live Translate

A real-time interpreter for game voice chat (Windows). It listens to whatever your PC is playing (Discord, in-game voice chat, anything), and a small window you can keep on a second monitor shows:

- **Who's talking and in what language**: detected automatically and shown with a flag.
- **What they said, the translation**, and **what they actually mean**: slang, sarcasm, callouts and tone.
- **6–8 AI reply options in their language**, with pronunciation for non-Latin scripts and an English gloss. Click one or press `1`–`8` to copy it.
- **An in-game overlay, like Discord's**: a see-through panel floats over the game with the latest translation and replies. Copy a reply with a hotkey without alt-tabbing (details below).
- **A "say something" box**: type in English and get it back in their language, the way a player would say it. Start with `french: ...` to pick a language yourself.

```
game audio ─► WASAPI loopback ─► VAD ─► clean-up (anti-aliased 16 kHz, high-pass, volume) ─┐
                                                                                            ▼
                         ┌── Gemini call A: exact transcript + language + translation ── shown first
   same clip, parallel ──┤
                         └── Gemini call B: 6-8 replies in their language ────────────── shown when ready
```

Only one API key is needed (Gemini). Each card shows how long the translation and the replies took.

## Setup

1. Install Python 3.10 or newer.
2. Get a free Gemini API key: https://aistudio.google.com/apikey
3. Double-click **`run.bat`**. The first run creates `.venv`, installs dependencies and opens `.env`. Paste your key, then run it again.

Manual alternative:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env   # then edit it
.venv\Scripts\python -m live_translate
```

The UI opens as a compact app window (Edge/Chrome `--app` mode). Drag it to your other monitor. It's also served at http://127.0.0.1:8765, so a browser tab works too.

## In-game overlay

The overlay starts with the app. It's a semi-transparent panel in the top-right corner of your main screen. Clicks pass straight through it, and it never takes focus away from the game.

| Hotkey | Action |
|---|---|
| `Ctrl+Shift+1` … `8` | Copy reply 1–8 to the clipboard, then paste it in game chat with `Ctrl+V` |
| `Ctrl+Shift+O` | Show or hide the overlay |
| `Ctrl+Shift+I` | Interactive mode: drag the panel somewhere else. Press it again to lock it |
| `Ctrl+Shift+C` | Clear the current card |

After `OVERLAY_HIDE_SECONDS` without new speech, the card shrinks to a small status line.

- **Set the game to *Borderless* or *Windowed fullscreen*.** In exclusive fullscreen, the game covers every other window, Discord's overlay included unless it hooks into the game.
- It's an ordinary window drawn on top of the game. It doesn't inject anything into the game's process, so anti-cheat systems have nothing to flag.
- Turn it off with `OVERLAY=0` or `--no-overlay`. It can also run alone: `python -m live_translate.overlay`.

## Options (`.env`)

| Setting | Default | What it does |
|---|---|---|
| `USER_LANGUAGE` | English | Language used for translations and explanations |
| `GEMINI_MODEL` | gemini-3.5-flash-lite | Fastest. `gemini-3.8-flash` is smarter with slang but slower |
| `GEMINI_THINKING` | minimal | `minimal` is quickest. `low`/`medium`/`high` think more (3.8 Flash needs `low` or higher) |
| `GAME` | *(blank)* | **Set this.** The game you're playing (e.g. `Valorant`), so callouts and map/agent names are heard correctly |
| `EXPECTED_LANGUAGES` | *(blank)* | **Set this.** Languages you usually hear (e.g. `Russian, Portuguese`). Helps with short clips |
| `GEMINI_REPLY_MODEL` | *(same)* | Use a different model just for the replies, e.g. `gemini-3.8-flash` for better replies while the translation stays fast |
| `AUDIO_DEVICE` | *(blank)* | Blank = loopback of your default output. `python -m live_translate --list-devices` lists the others (pick a mic to translate people in the room) |
| `SILENCE_MS` | 700 | Pause length that ends a sentence. Raise it if long sentences get split |
| `MAX_SEGMENT_SECONDS` | 20 | Longest clip. A longer monologue is split at its quietest point |
| `VAD_SENSITIVITY` | 3.0 | Raise it if game sounds trigger cards |
| `OVERLAY_POSITION` | top-right | `top-right`, `top-left`, `middle-right`, `middle-left` |
| `OVERLAY_SCALE` / `OVERLAY_WIDTH` / `OVERLAY_OPACITY` | 1.0 / 380 / 0.88 | Size and see-through level of the overlay |
| `OVERLAY_HOTKEY_MODS` | ctrl+shift | Modifier keys for the hotkeys, e.g. `ctrl+alt` if a game already uses Ctrl+Shift |
| `STT_PROVIDER` | gemini | `groq` = transcribe with Groq Whisper first (needs `GROQ_API_KEY` and `pip install groq`) |

Flags: `--no-window` (no second-monitor window), `--no-overlay`, `--port 9000`, `--list-devices`.

## Tips

- If you play through a headset, the default device already captures your teammates' voices. Your own mic isn't captured, so it won't translate you.
- Clips that turn out to be only game sounds are dropped automatically. If loud games still cause too many, raise `VAD_SENSITIVITY`, or route voice chat to its own output device and set `AUDIO_DEVICE` to that device's loopback.
- The app keeps the last few lines of conversation as context, so replies follow the conversation, and a sentence that was split in two is still understood.
- **Accuracy checklist:** set `GAME` and `EXPECTED_LANGUAGES`, keep game volume lower than voice chat, and if a language is still often misheard, try `GEMINI_MODEL=gemini-3.8-flash` with `GEMINI_THINKING=low`. It's slower but hears better.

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

Only one API key is needed (Gemini), or none at all in offline mode (below). Each card shows how long the translation and the replies took.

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

## Offline mode (local GPU, fastest)

Set `ENGINE=local` to run speech recognition and translation on your own GPU, with no internet and no API key:

- **Live text while they talk**: the transcript and translation update about every 0.4 s as the person speaks.
- **Final translation ~0.2–0.3 s after they stop.** Measured on an RTX 5080 Laptop: speech-to-text 113–143 ms and translation 48–118 ms per sentence, plus the 450 ms pause that marks the end of a sentence.
- **Set the language beforehand** with `SOURCE_LANGUAGE=ru` (or `Russian`). That skips language detection: in tests, speech-to-text took ~170 ms instead of ~260 ms on a long sentence, and it's more accurate. Leave it blank to auto-detect.
- Reply suggestions still come from Gemini if `GEMINI_API_KEY` is set. They arrive a moment later and never slow down the translation. Without a key, or with `LOCAL_REPLIES=0`, it's fully offline (translation only).

| Step | Model | Size |
|---|---|---|
| Speech to text + language | Whisper large-v3-turbo ([faster-whisper](https://github.com/SYSTRAN/faster-whisper), float16) | 1.6 GB |
| Translation | NLLB-200 distilled 600M (CTranslate2) | 0.6 GB |

**Setup:** double-click `setup-local.bat`. It installs the extra packages from `requirements-local.txt` (~1.4 GB, mostly NVIDIA's GPU libraries) and downloads both models into `models/` (~2.2 GB). Then set `ENGINE=local` in `.env` and run `run.bat`. The first start takes ~15 s while the GPU prepares the models. After that it's instant.

### Requirements

| | Minimum | Recommended |
|---|---|---|
| GPU | NVIDIA, 4 GB VRAM, recent driver | 6 GB+ VRAM (the models use ~3.6 GB while running) |
| No NVIDIA GPU | Works on the CPU (`LOCAL_DEVICE=cpu`), but expect ~1–3 s per sentence | — |
| RAM | 8 GB | 16 GB |
| Disk | ~4 GB (packages + models) | — |
| OS / Python | Windows 10/11, Python 3.10+ | — |

Notes:
- **NLLB-200 is licensed CC-BY-NC 4.0, so it's for non-commercial use only.** Whisper is MIT.
- The models share the GPU with your game. If FPS drops, set `PARTIAL_MS=0` to turn off the live text. Only finished sentences are then processed.
- Local mode translates faithfully, but it doesn't explain slang or tone the way Gemini does. Use `ENGINE=gemini` when that matters more than speed.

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
| `ENGINE` | gemini | `gemini` (cloud) or `local` (offline on your GPU, see above) |
| `SOURCE_LANGUAGE` | *(blank)* | The language the other players speak. Blank = auto-detect |
| `PARTIAL_MS` | 400 | Local mode: how often the live text refreshes. `0` = off |
| `USER_LANGUAGE` | English | Language used for translations and explanations |
| `GEMINI_MODEL` | gemini-3.5-flash-lite | Fastest. `gemini-3.8-flash` is smarter with slang but slower |
| `GEMINI_THINKING` | minimal | `minimal` is quickest. `low`/`medium`/`high` think more (3.8 Flash needs `low` or higher) |
| `GAME` | *(blank)* | **Set this.** The game you're playing (e.g. `Valorant`), so callouts and map/agent names are heard correctly |
| `EXPECTED_LANGUAGES` | *(blank)* | **Set this.** Languages you usually hear (e.g. `Russian, Portuguese`). Helps with short clips |
| `GEMINI_REPLY_MODEL` | *(same)* | Use a different model just for the replies, e.g. `gemini-3.8-flash` for better replies while the translation stays fast |
| `AUDIO_DEVICE` | *(blank)* | Blank = loopback of your default output. `python -m live_translate --list-devices` lists the others (pick a mic to translate people in the room) |
| `SILENCE_MS` | 700 (local: 450) | Pause length that ends a sentence. Raise it if long sentences get split |
| `MAX_SEGMENT_SECONDS` | 20 | Longest clip. A longer monologue is split at its quietest point |
| `VAD_SENSITIVITY` | 3.0 | Raise it if game sounds trigger cards |
| `OVERLAY_POSITION` | top-right | `top-right`, `top-left`, `middle-right`, `middle-left` |
| `OVERLAY_SCALE` / `OVERLAY_WIDTH` / `OVERLAY_OPACITY` | 1.0 / 380 / 0.88 | Size and see-through level of the overlay |
| `OVERLAY_HOTKEY_MODS` | ctrl+shift | Modifier keys for the hotkeys, e.g. `ctrl+alt` if a game already uses Ctrl+Shift |
| `STT_PROVIDER` | gemini | `groq` = transcribe with Groq Whisper first (needs `GROQ_API_KEY` and `pip install groq`) |

Flags: `--download-models`, `--no-window` (no second-monitor window), `--no-overlay`, `--port 9000`, `--list-devices`.

## Tips

- If you play through a headset, the default device already captures your teammates' voices. Your own mic isn't captured, so it won't translate you.
- Clips that turn out to be only game sounds are dropped automatically. If loud games still cause too many, raise `VAD_SENSITIVITY`, or route voice chat to its own output device and set `AUDIO_DEVICE` to that device's loopback.
- The app keeps the last few lines of conversation as context, so replies follow the conversation, and a sentence that was split in two is still understood.
- **Accuracy checklist:** set `GAME` and `EXPECTED_LANGUAGES`, keep game volume lower than voice chat, and if a language is still often misheard, try `GEMINI_MODEL=gemini-3.8-flash` with `GEMINI_THINKING=low`. It's slower but hears better.

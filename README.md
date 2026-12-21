# Live Translate

A real-time interpreter for game voice chat (Windows). It listens to whatever your PC is playing (Discord, in-game voice chat, anything), and a small window you can keep on a second monitor shows:

- **Who's talking and in what language**: detected automatically and shown with a flag.
- **What they said, the translation**, and **what they actually mean**: slang, sarcasm, callouts and tone.
- **6–8 AI reply options in their language**, with pronunciation for non-Latin scripts and an English gloss. Click one or press `1`–`8` to copy it.
- **A "say something" box**: type in English and get it back in their language, the way a player would say it. Start with `french: ...` to pick a language yourself.

```
game audio ─► WASAPI loopback ─► VAD (cuts sentences) ─► Gemini 3.5 Flash-Lite (audio in)
                                                         hears + detects language + translates
                                                         + meaning + replies, in ONE call
                                                                     │
                                  UI window ◄── websocket ◄──────────┘
```

Only one API key is needed (Gemini). Each card shows how long the AI took.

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

## Options (`.env`)

| Setting | Default | What it does |
|---|---|---|
| `USER_LANGUAGE` | English | Language used for translations and explanations |
| `GEMINI_MODEL` | gemini-3.5-flash-lite | Fastest. `gemini-3.8-flash` is smarter with slang but slower |
| `GEMINI_THINKING` | minimal | `minimal` is quickest. `low`/`medium`/`high` think more (3.8 Flash needs `low` or higher) |
| `AUDIO_DEVICE` | *(blank)* | Blank = loopback of your default output. `python -m live_translate --list-devices` lists the others (pick a mic to translate people in the room) |
| `SILENCE_MS` | 600 | Pause length that ends a sentence |
| `VAD_SENSITIVITY` | 3.0 | Raise it if game sounds trigger cards |
| `STT_PROVIDER` | gemini | `groq` = transcribe with Groq Whisper first (needs `GROQ_API_KEY` and `pip install groq`) |

Flags: `--no-window` (server only), `--port 9000`, `--list-devices`.

## Tips

- If you play through a headset, the default device already captures your teammates' voices. Your own mic isn't captured, so it won't translate you.
- Clips that turn out to be only game sounds are dropped automatically. If loud games still cause too many, raise `VAD_SENSITIVITY`, or route voice chat to its own output device and set `AUDIO_DEVICE` to that device's loopback.
- The app keeps the last few lines of conversation as context, so replies follow the conversation.

# Live Translate

A real-time interpreter for game voice chat (Windows). It listens to whatever your PC is playing (Discord, in-game voice chat, anything), and a small window you can keep on a second monitor shows:

- **Who's talking and in what language**: detected automatically and shown with a flag.
- **The translation**, plus **what they actually mean**: slang, sarcasm, callouts and tone.
- **6–8 AI reply options in their language**, with pronunciation for non-Latin scripts and an English gloss. Click one or press `1`–`8` to copy it.
- **A "say something" box**: type in English and get it back in their language, the way a player would say it.

```
game audio ─► WASAPI loopback ─► VAD (cuts sentences) ─► Groq Whisper (STT + language)
                                                              │  ~0.3 s
                                                              ▼
                     UI window ◄── websocket ◄── Claude Opus 5.5, fast mode, low effort
                                                 (translate + meaning + replies in one call)
```

The original text shows up as soon as Whisper returns. The translation and replies arrive right after, in one structured Claude call. Each card shows how long the AI step took (⚡ = fast mode).

## Setup

1. Install Python 3.10 or newer.
2. Get keys:
   - **Groq** (speech-to-text, free tier): https://console.groq.com/keys
   - **Claude**: run `ant auth login` (opens a browser to sign in to the Claude Console, no key needed), **or** create an API key in the Console.
3. Double-click **`run.bat`**. The first run creates `.venv`, installs dependencies and opens `.env`. Fill it in, then run it again.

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
| `AUDIO_DEVICE` | *(blank)* | Blank = loopback of your default output. `python -m live_translate --list-devices` lists the others (pick a mic to translate people in the room) |
| `FAST_MODE` | 1 | Claude fast mode (up to 2.5× faster output, premium pricing). If it's unavailable or rate-limited, the app drops to standard speed on its own |
| `CLAUDE_EFFORT` | low | `low` is quickest. Raise it for subtler slang and context |
| `CLAUDE_MODEL` | claude-opus-5-5 | Any Claude model ID |
| `SILENCE_MS` | 600 | Pause length that ends a sentence |
| `VAD_SENSITIVITY` | 3.0 | Raise it if game sounds trigger transcriptions |

Flags: `--no-window` (server only), `--port 9000`, `--list-devices`.

## Tips

- If you play through a headset, the default device already captures your teammates' voices. Your own mic isn't captured, so it won't translate you.
- Loud game audio can trigger false segments. Raise `VAD_SENSITIVITY`, or route voice chat to its own output device and set `AUDIO_DEVICE` to that device's loopback.
- The app keeps the last few lines of conversation as context, so replies follow the conversation.

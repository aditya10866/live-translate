"""Entry point:  python -m live_translate  [--list-devices] [--no-window] [--no-overlay] [--port N]"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from dotenv import load_dotenv


def open_window(url: str) -> None:
    """Open a chromeless app window (Edge/Chrome --app) you can drag to another monitor."""
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).exists():
            profile = Path(os.getenv("LOCALAPPDATA", ".")) / "live-translate" / "window-profile"
            subprocess.Popen([exe, f"--app={url}", "--window-size=460,820", f"--user-data-dir={profile}"])
            return
    webbrowser.open(url)


def main() -> None:
    load_dotenv(Path.cwd() / ".env")
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    ap = argparse.ArgumentParser(prog="live_translate")
    ap.add_argument("--list-devices", action="store_true", help="show audio devices and exit")
    ap.add_argument("--download-models", action="store_true", help="download the local Whisper + NLLB models (~2.3 GB)")
    ap.add_argument("--no-window", action="store_true", help="don't auto-open the UI window")
    ap.add_argument("--no-overlay", action="store_true", help="don't start the in-game overlay")
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))
    args = ap.parse_args()

    if args.list_devices:
        from .audio import list_devices

        for d in list_devices():
            tag = "LOOPBACK (what you hear)" if d["loopback"] else "input (mic)"
            print(f"[{d['index']:>3}] {d['name']}  - {tag}, {d['rate']} Hz")
        print("\nSet AUDIO_DEVICE=<index> in .env to pick one (default: loopback of your default output).")
        return

    if args.download_models:
        from .local_engine import download_models

        download_models()
        return

    local = os.getenv("ENGINE", "gemini").lower() == "local"
    if local:
        from .local_engine import DEFAULT_NLLB, DEFAULT_WHISPER

        for d in (os.getenv("WHISPER_MODEL_DIR") or DEFAULT_WHISPER, os.getenv("NLLB_MODEL_DIR") or DEFAULT_NLLB):
            if not (Path(d) / "model.bin").exists():
                sys.exit(f"Local model missing in {d}. Run: python -m live_translate --download-models")
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            print("No GEMINI_API_KEY: running fully offline (translation only, no reply suggestions).")
    elif not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
        sys.exit("GEMINI_API_KEY is missing. Copy .env.example to .env and add your key (free at https://aistudio.google.com/apikey),\n"
                 "or set ENGINE=local to run offline on your GPU.")
    if os.getenv("STT_PROVIDER", "gemini").lower() == "groq" and not os.getenv("GROQ_API_KEY"):
        sys.exit("STT_PROVIDER=groq but GROQ_API_KEY is missing.")

    import uvicorn

    from .server import create_app

    url = f"http://127.0.0.1:{args.port}"
    if not args.no_window:
        threading.Thread(target=lambda: (time.sleep(1.2), open_window(url)), daemon=True).start()
    overlay = None
    if not args.no_overlay and os.getenv("OVERLAY", "1") not in ("0", "false", "False"):
        overlay = subprocess.Popen([sys.executable, "-m", "live_translate.overlay",
                                    "--url", f"ws://127.0.0.1:{args.port}/ws"],
                                   cwd=str(Path(__file__).resolve().parent.parent))
        print("In-game overlay on. Ctrl+Shift+1-8 copy a reply, Ctrl+Shift+O show/hide, Ctrl+Shift+I move it.")
    print(f"Live Translate running at {url}  (Ctrl+C to quit)")
    try:
        uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        if overlay:
            overlay.terminate()


if __name__ == "__main__":
    main()

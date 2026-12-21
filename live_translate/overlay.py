"""In-game overlay: a see-through, click-through panel that floats over the game.

It never takes focus from the game. Global hotkeys (default Ctrl+Shift+...):
  1-8  copy reply N to the clipboard       O  show / hide the overlay
  I    toggle interactive mode (drag it)   C  clear

Works over games in windowed or borderless-windowed mode. Exclusive fullscreen
draws over everything else, so switch the game to borderless if you can't see it.

Run on its own:  python -m live_translate.overlay [--url ws://127.0.0.1:8765/ws]
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import queue
import threading
import time
import tkinter as tk
from ctypes import wintypes

from websockets.sync.client import connect

user32 = ctypes.windll.user32

# Win32 window style bits
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020  # clicks pass through to the game
WS_EX_TOOLWINDOW = 0x00000080  # no taskbar / alt-tab entry
WS_EX_NOACTIVATE = 0x08000000  # never steals focus (would minimise fullscreen games)
WS_EX_TOPMOST = 0x00000008
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
WM_HOTKEY = 0x0312

BG = "#0e0f12"
FG = "#e8e9ec"
MUTED = "#8b8f99"
ACCENT = "#7cc4ff"
TONE_COLORS = {"hostile": "#ff8a8a", "annoyed": "#ff8a8a", "urgent": "#f2b45a",
               "friendly": "#5bd69a", "joking": "#5bd69a"}

_get_style = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
_set_style = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
_get_style.restype = ctypes.c_ssize_t
_set_style.restype = ctypes.c_ssize_t
_set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]


def _parse_mods(spec: str) -> int:
    m = 0
    for part in spec.lower().replace(" ", "").split("+"):
        m |= {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "shift": MOD_SHIFT, "alt": MOD_ALT}.get(part, 0)
    return m or (MOD_CONTROL | MOD_SHIFT)


class Hotkeys(threading.Thread):
    """RegisterHotKey works system-wide, including while the game has focus."""

    def __init__(self, mods: int, out: "queue.Queue[tuple]"):
        super().__init__(daemon=True, name="hotkeys")
        self.mods = mods | MOD_NOREPEAT
        self.out = out
        self.failed: list[str] = []

    def run(self) -> None:
        bindings = {i: ("copy", i) for i in range(1, 9)}  # ids 1..8 -> keys '1'..'8'
        keys = {i: 0x30 + i for i in range(1, 9)}
        for hid, (vk, action) in {20: (ord("O"), "toggle"), 21: (ord("I"), "interactive"),
                                  22: (ord("C"), "clear")}.items():
            bindings[hid] = (action, None)
            keys[hid] = vk
        for hid, vk in keys.items():
            if not user32.RegisterHotKey(None, hid, self.mods, vk):
                self.failed.append(chr(vk))
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in bindings:
                self.out.put(("hotkey",) + bindings[msg.wParam])


class Link(threading.Thread):
    """Websocket client to the Live Translate server; reconnects forever."""

    def __init__(self, url: str, out: "queue.Queue[tuple]"):
        super().__init__(daemon=True, name="link")
        self.url = url
        self.out = out
        self.ws = None

    def run(self) -> None:
        while True:
            try:
                with connect(self.url, open_timeout=3) as ws:
                    self.ws = ws
                    self.out.put(("status", True))
                    for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") != "level":
                            self.out.put(("msg", msg))
            except Exception:
                pass
            self.ws = None
            self.out.put(("status", False))
            time.sleep(1.5)

    def send(self, msg: dict) -> None:
        try:
            if self.ws:
                self.ws.send(json.dumps(msg))
        except Exception:
            pass


class Overlay:
    def __init__(self, url: str, mods: int, width: int, position: str, opacity: float, hide_after: float, scale: float):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
        except Exception:
            pass
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.link = Link(url, self.q)
        self.hotkeys = Hotkeys(mods, self.q)
        self.hide_after = hide_after
        self.visible = True
        self.interactive = False
        self.current: dict | None = None
        self.last_activity = 0.0
        self.pending_id = None

        r = self.root = tk.Tk()
        r.title("Live Translate overlay")
        r.overrideredirect(True)
        r.configure(bg=BG)
        r.attributes("-topmost", True)
        r.attributes("-alpha", opacity)
        s = scale * (r.winfo_fpixels("1i") / 96.0)  # follow Windows display scaling
        self.f_small = ("Segoe UI", round(9 * scale))  # points already follow DPI
        self.f_sub = ("Segoe UI", round(8 * scale))
        self.f_main = ("Segoe UI Semibold", round(12 * scale))
        self.f_reply = ("Segoe UI Semibold", round(10 * scale))
        self.width = int(width * s)
        self.wrap = self.width - int(28 * s)

        self.frame = tk.Frame(r, bg=BG, padx=int(12 * s), pady=int(8 * s),
                              highlightthickness=1, highlightbackground="#24272e")
        self.frame.pack(fill="both", expand=True)
        self.header = tk.Label(self.frame, bg=BG, fg=MUTED, font=self.f_small, anchor="w", justify="left")
        self.header.pack(fill="x")
        self.body = tk.Frame(self.frame, bg=BG)
        self.body.pack(fill="x")
        self._set_header("connecting…")

        r.update_idletasks()
        self._place(position)
        self.hwnd = user32.GetParent(r.winfo_id()) or r.winfo_id()
        self._apply_styles()

        # drag support (only matters in interactive mode)
        for w in (self.frame, self.header):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

    # ---- window plumbing ------------------------------------------------
    def _place(self, position: str) -> None:
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        m = 24
        x = m if "left" in position else sw - self.width - m
        y = m if "top" in position else int(sh * 0.45)
        self.root.geometry(f"{self.width}x10+{x}+{y}")

    def _apply_styles(self) -> None:
        style = _get_style(self.hwnd, GWL_EXSTYLE)
        style |= WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
        if self.interactive:
            style &= ~WS_EX_TRANSPARENT
        else:
            style |= WS_EX_TRANSPARENT
        _set_style(self.hwnd, GWL_EXSTYLE, style)
        self._raise()

    def _raise(self) -> None:
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def _fit(self) -> None:
        self.root.update_idletasks()
        h = self.frame.winfo_reqheight()
        self.root.geometry(f"{self.width}x{h}+{self.root.winfo_x()}+{self.root.winfo_y()}")

    def _drag_start(self, e) -> None:
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag_move(self, e) -> None:
        if self.interactive:
            self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    # ---- rendering ------------------------------------------------------
    def _set_header(self, text: str, color: str = MUTED) -> None:
        mode = "  ·  INTERACTIVE (drag me)" if self.interactive else ""
        self.header.configure(text=text + mode, fg=color)
        self._fit()

    def _clear_body(self) -> None:
        for w in self.body.winfo_children():
            w.destroy()

    def _label(self, text, font, fg=FG, pady=(0, 0)):
        lb = tk.Label(self.body, text=text, font=font, fg=fg, bg=BG, anchor="w",
                      justify="left", wraplength=self.wrap)
        lb.pack(fill="x", pady=pady)
        return lb

    def render(self, a: dict) -> None:
        self.current = a
        self._clear_body()
        tone = a.get("tone", "")
        bits = [a.get("language", "?"), tone, "● live" if a.get("live") else f"{a.get('ai_ms', 0)}ms"]
        self._set_header("  ·  ".join(b for b in bits if b), ACCENT if a.get("live") else TONE_COLORS.get(tone, MUTED))
        self._label(a.get("heard", ""), self.f_sub, MUTED, (2, 0))
        self._label(a.get("translation", ""), self.f_main, FG, (0, 0))
        if a.get("meaning"):
            self._label(a["meaning"], self.f_sub, ACCENT, (0, 4))
        if "replies" not in a and a.get("replies_pending"):
            self._label("replies…", self.f_sub, MUTED, (2, 0))
        for i, r in enumerate(a.get("replies", [])[:8], 1):
            row = tk.Frame(self.body, bg=BG)
            row.pack(fill="x", pady=(2, 0))
            tk.Label(row, text=str(i), font=self.f_sub, fg=MUTED, bg=BG, width=2, anchor="nw").pack(side="left", anchor="n")
            col = tk.Frame(row, bg=BG)
            col.pack(side="left", fill="x")
            tk.Label(col, text=r["text"], font=self.f_reply, fg=FG, bg=BG, anchor="w",
                     justify="left", wraplength=self.wrap - 24).pack(fill="x")
            sub = (r["romanized"] + " · " if r.get("romanized") else "") + r.get("english", "")
            tk.Label(col, text=sub, font=self.f_sub, fg=MUTED, bg=BG, anchor="w",
                     justify="left", wraplength=self.wrap - 24).pack(fill="x")
        self._fit()
        self._show(True)

    def _collapse(self) -> None:
        self._clear_body()
        lang = self.current.get("language") if self.current else None
        self._set_header("listening" + (f"  ·  last: {lang}" if lang else "") + "  ·  Ctrl+Shift+1-8 copies")

    def _show(self, on: bool) -> None:
        self.visible = on
        (self.root.deiconify if on else self.root.withdraw)()
        if on:
            self._apply_styles()

    def _toast(self, text: str) -> None:
        self._set_header(text, "#5bd69a")

    # ---- events ---------------------------------------------------------
    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "status":
            self._set_header("listening" if item[1] else "not connected - is Live Translate running?",
                             MUTED if item[1] else "#ff8a8a")
        elif kind == "msg":
            m = item[1]
            t = m.get("type")
            if t == "heard":
                self.pending_id = m.get("id")
                if not self.body.winfo_children():  # only when collapsed; don't hide the last card
                    self._set_header("hearing someone…")
            elif t == "partial":
                if not (self.current and self.current.get("id") == m.get("id") and not self.current.get("live")):
                    self.last_activity = time.time()
                    self.render({**m, "live": True, "tone": "", "ai_ms": None})
            elif t == "status":
                if not self.body.winfo_children():
                    self._set_header(m.get("text", ""))
            elif t == "analysis":
                self.last_activity = time.time()
                self.render(m)
            elif t == "replies" and self.current and self.current.get("id") == m.get("id"):
                self.render({**self.current, "replies": m.get("replies", [])})
            elif t == "error" and m.get("id"):
                self._set_header(f"error: {m.get('message', '')[:80]}", "#ff8a8a")
        elif kind == "hotkey":
            action, n = item[1], item[2]
            if action == "copy" and self.current:
                replies = self.current.get("replies", [])
                if n <= len(replies):
                    text = replies[n - 1]["text"]
                    self.root.clipboard_clear()
                    self.root.clipboard_append(text)
                    self.root.update()  # keep clipboard owned/flushed
                    self.link.send({"type": "used_reply", "text": text})
                    self._toast(f"copied {n}: {text[:40]}")
                    self.last_activity = time.time()
            elif action == "toggle":
                self._show(not self.visible)
            elif action == "interactive":
                self.interactive = not self.interactive
                self._apply_styles()
                self._set_header("interactive: drag to move, Ctrl+Shift+I to lock" if self.interactive else "locked (click-through)")
            elif action == "clear":
                self.current = None
                self._collapse()

    def _tick(self) -> None:
        try:
            while True:
                self._handle(self.q.get_nowait())
        except queue.Empty:
            pass
        if (self.hide_after > 0 and self.current and self.body.winfo_children()
                and time.time() - self.last_activity > self.hide_after and not self.interactive):
            self._collapse()
        self.root.after(50, self._tick)

    def _keep_on_top(self) -> None:
        if self.visible:
            self._raise()  # games sometimes push themselves above topmost windows
        self.root.after(2000, self._keep_on_top)

    def run(self) -> None:
        self.link.start()
        self.hotkeys.start()
        self.root.after(50, self._tick)
        self.root.after(2000, self._keep_on_top)
        self.root.after(800, self._report_hotkey_failures)
        self.root.mainloop()

    def _report_hotkey_failures(self) -> None:
        if self.hotkeys.failed:
            self._set_header(f"hotkeys taken by another app: {', '.join(self.hotkeys.failed)}  (set OVERLAY_HOTKEY_MODS)",
                             "#f2b45a")


def main() -> None:
    from dotenv import load_dotenv
    from pathlib import Path

    load_dotenv(Path.cwd() / ".env")
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    ap = argparse.ArgumentParser(prog="live_translate.overlay")
    ap.add_argument("--url", default=f"ws://127.0.0.1:{os.getenv('PORT', '8765')}/ws")
    args = ap.parse_args()
    Overlay(
        url=args.url,
        mods=_parse_mods(os.getenv("OVERLAY_HOTKEY_MODS", "ctrl+shift")),
        width=int(os.getenv("OVERLAY_WIDTH", "380")),
        position=os.getenv("OVERLAY_POSITION", "top-right"),
        opacity=float(os.getenv("OVERLAY_OPACITY", "0.88")),
        hide_after=float(os.getenv("OVERLAY_HIDE_SECONDS", "25")),
        scale=float(os.getenv("OVERLAY_SCALE", "1.0")),
    ).run()


if __name__ == "__main__":
    main()

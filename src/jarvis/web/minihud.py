"""The mini HUD: a small always-on-top window that appears whenever the HUD page isn't the window in
front (another app is, the browser is minimized, or no HUD page is open), so you can see at a glance
whether Jarvis is listening, thinking or speaking, and switch the microphone and spoken replies, or
stop him, without going back to the browser.

* drag it anywhere (the position is remembered in data/minihud.json)
* MIC / SPEAK switch the microphone and spoken replies; STOP stops what Jarvis is doing right now
  (speech, the answer being written, listening) without muting him
* ⤢ brings the HUD page to the front; × hides the window until the next time you leave the HUD
Runs its own Tk loop on a background thread; everything it shows comes from the hub's events.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time

from ..config import PROJECT_ROOT

log = logging.getLogger(__name__)
POS_PATH = PROJECT_ROOT / "data" / "minihud.json"

BG, PANEL, LINE, DIM, TEXT = "#050d17", "#0a1826", "#1d3a52", "#6f8ea5", "#d4f3ff"
STATE = {   # status -> (label, accent colour)
    "idle": ("STANDING BY", "#35e3ff"), "listening": ("LISTENING", "#8ef1ff"),
    "thinking": ("THINKING", "#ffb547"), "speaking": ("SPEAKING", "#3dffb0"),
    "error": ("PROBLEM", "#ff5468"), "offline": ("OFFLINE", "#5a6e82"),
}
GREEN, RED = "#3dffb0", "#ff5468"


def should_show(focused: bool, clients: int, snoozed: bool) -> bool:
    """Shown unless the HUD page is open and in front (or the user hid it with ×)."""
    return not snoozed and not (focused and clients > 0)


class MiniHud:
    W, H = 372, 124

    def __init__(self, ctl, hub, name: str = "Jarvis", hud_url: str = ""):
        self.ctl, self.hub, self.name, self.hud_url = ctl, hub, name, hud_url
        self.app_window = True
        self.q: queue.Queue[dict] = queue.Queue()
        self.snoozed = False
        self._was_focused = False
        self._unfocused_since = time.time()
        hub.listeners.append(self._event)

    def _event(self, ev: dict) -> None:
        if ev.get("type") in ("state", "say", "user", "assistant", "settings", "notice", "level"):
            self.q.put(ev)

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="mini-hud").start()

    # ------------------------------------------------------------ the window (Tk thread only)
    def _run(self) -> None:
        try:
            self._build()
            self.root.mainloop()
        except Exception:
            log.exception("mini HUD failed")

    def _build(self) -> None:
        import tkinter as tk

        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        self.root = root = tk.Tk()
        s = self.s = root.winfo_fpixels("1i") / 96.0
        px = self.px = lambda v: int(round(v * s))
        root.title(f"{self.name} mini HUD")
        root.overrideredirect(True)                       # no title bar, no taskbar button
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.97)
        root.configure(bg=LINE)
        w, h = px(self.W), px(self.H)
        x, y = self._load_pos(w, h)
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.withdraw()

        inner = tk.Frame(root, bg=BG)
        inner.place(x=1, y=1, width=w - 2, height=h - 2)
        self.cv = tk.Canvas(inner, width=px(64), height=px(64), bg=BG, highlightthickness=0)
        self.cv.place(x=px(10), y=px(12))
        self.glow = self.cv.create_oval(px(2), px(2), px(62), px(62), outline="", fill="#0c2235")
        self.ring = self.cv.create_oval(px(6), px(6), px(58), px(58), outline="#35e3ff", width=px(2))
        self.core = self.cv.create_oval(px(20), px(20), px(44), px(44), outline="", fill="#35e3ff")

        f_small = ("Cascadia Mono", 8)
        self.title_lbl = tk.Label(inner, text=self.name.upper(), fg=DIM, bg=BG, font=f_small, anchor="w")
        self.title_lbl.place(x=px(84), y=px(8))
        self.state_lbl = tk.Label(inner, text="STANDING BY", fg="#35e3ff", bg=BG,
                                  font=("Cascadia Mono", 11, "bold"), anchor="w")
        self.state_lbl.place(x=px(84), y=px(22))
        self.text_lbl = tk.Label(inner, text="", fg=TEXT, bg=BG, font=("Segoe UI", 9), anchor="nw",
                                 justify="left", wraplength=px(272))
        self.text_lbl.place(x=px(84), y=px(44), width=px(278), height=px(36))

        # top-right: open the HUD, hide
        self.open_btn = self._button(inner, "⤢", self._open_hud, px(self.W - 52), px(4), px(22), tip=True)
        self.hide_btn = self._button(inner, "×", self._snooze, px(self.W - 28), px(4), px(22), tip=True)
        # bottom row: MIC, SPEAK, STOP
        y0 = px(self.H - 36)
        self.mic_btn = self._button(inner, "● MIC", lambda: self._toggle("mic"), px(84), y0, px(82))
        self.spk_btn = self._button(inner, "● SPEAK", lambda: self._toggle("speak"), px(172), y0, px(90))
        self.stop_btn = self._button(inner, "■ STOP", self._stop, px(268), y0, px(92), stop=True)

        for wdg in (root, inner, self.cv, self.title_lbl, self.state_lbl, self.text_lbl):
            wdg.bind("<ButtonPress-1>", self._drag_start)
            wdg.bind("<B1-Motion>", self._drag)
            wdg.bind("<ButtonRelease-1>", self._drag_end)
            wdg.bind("<Double-Button-1>", lambda e: self._open_hud())

        self._accent = "#35e3ff"
        self._status = "idle"
        self._pulse = 0.0
        self._level = 0.0
        self._settings(self.ctl.settings())
        self._set_state(self.hub.state.get("status", "idle"), "")
        root.after(60, self._tick)

    def _button(self, parent, text, cmd, x, y, w, stop=False, tip=False):
        import tkinter as tk

        fg = RED if stop else TEXT
        b = tk.Label(parent, text=text, fg=fg, bg=PANEL if not tip else BG, font=("Cascadia Mono", 9, "bold"),
                     cursor="hand2", highlightthickness=1, highlightbackground=LINE if not tip else BG)
        b.place(x=x, y=y, width=w, height=self.px(26 if not tip else 22))
        b.bind("<Button-1>", lambda e: (cmd(), "break")[1])
        b.bind("<Enter>", lambda e: b.configure(highlightbackground=RED if stop else "#35e3ff"))
        b.bind("<Leave>", lambda e: b.configure(highlightbackground=LINE if not tip else BG))
        return b

    # ---- state
    def _settings(self, s: dict) -> None:
        voice = s.get("voice_available", False)
        mic, spk = voice and s.get("mic"), voice and s.get("speak")
        self.mic_btn.configure(text="● MIC", fg=GREEN if mic else RED)
        self.spk_btn.configure(text="● SPEAK", fg=GREEN if spk else RED)
        self._mic, self._spk = bool(s.get("mic")), bool(s.get("speak"))

    def _set_state(self, status: str, detail: str) -> None:
        label, accent = STATE.get(status, STATE["idle"])
        self._status, self._accent = status, accent
        self.state_lbl.configure(text=label, fg=accent)
        self.cv.itemconfigure(self.ring, outline=accent)
        self.cv.itemconfigure(self.core, fill=accent)
        if status == "thinking" and detail:
            self._text(detail)

    def _text(self, text: str) -> None:
        text = " ".join(str(text).split())
        self.text_lbl.configure(text=(text[:150] + "…") if len(text) > 150 else text)

    def _tick(self) -> None:
        try:
            while True:
                ev = self.q.get_nowait()
                k = ev.get("type")
                if k == "state":
                    self._set_state(ev.get("status", "idle"), ev.get("detail", ""))
                elif k == "say":
                    self._text(ev.get("text", ""))
                elif k == "user":
                    self._text(f"“{ev.get('text', '')}”")
                elif k == "assistant" and not self.ctl.speak_replies:
                    self._text(ev.get("text", ""))
                elif k == "notice" and ev.get("text") == "Stopped.":
                    self._text("Stopped.")
                elif k == "settings":
                    self._settings(ev)
                elif k == "level":
                    self._level = max(float(ev.get("mic", 0)) * 9 if self._status == "listening" else 0,
                                      float(ev.get("spk", 0)) * 7 if self._status == "speaking" else 0)
        except queue.Empty:
            pass
        self._animate()
        self._visibility()
        self.root.after(60, self._tick)

    def _animate(self) -> None:
        px = self.px
        active = self._status in ("listening", "thinking", "speaking")
        self._pulse = (self._pulse + (0.22 if self._status == "thinking" else 0.12)) % 6.283
        import math

        breathe = (math.sin(self._pulse) + 1) / 2 if active else 0.3
        lvl = min(1.0, self._level)
        d = px(3) * breathe + px(5) * lvl
        self.cv.coords(self.ring, px(6) - d, px(6) - d, px(58) + d, px(58) + d)
        c = px(12) - px(4) * lvl - px(2) * breathe
        self.cv.coords(self.core, px(32) - c, px(32) - c, px(32) + c, px(32) + c)
        # a soft glow in the accent colour while active
        self.cv.itemconfigure(self.glow, fill=self._mix(self._accent, BG, 0.25 + 0.25 * breathe if active else 0.12))

    @staticmethod
    def _mix(a: str, b: str, t: float) -> str:
        ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
        cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{int(cb[i] + (ca[i] - cb[i]) * t):02x}" for i in range(3))

    def _visibility(self) -> None:
        focused = self.ctl.hud_focused and bool(self.hub.clients)
        if focused:
            self.snoozed = False                  # × lasts until the user comes back to the HUD
            self._unfocused_since = 0.0
        elif not self._unfocused_since:
            self._unfocused_since = time.time()
        # a short grace period so clicking between windows doesn't flash it
        want = should_show(focused, len(self.hub.clients), self.snoozed) and \
            (time.time() - (self._unfocused_since or time.time()) > 0.6 or not self.hub.clients)
        shown = self.root.state() != "withdrawn"
        if want and not shown:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
        elif not want and shown:
            self.root.withdraw()

    # ---- buttons
    def _toggle(self, what: str) -> None:
        if not self.ctl.voice_enabled:
            return
        self.ctl.update({what: not (self._mic if what == "mic" else self._spk)})

    def _stop(self) -> None:
        self.ctl.request_stop("mini window")
        self._text("Stopped.")

    def _snooze(self) -> None:
        self.snoozed = True
        self.root.withdraw()

    def _open_hud(self) -> None:
        """Bring the browser window showing the HUD to the front (or open the HUD)."""
        try:
            import win32con
            import win32gui

            want = f"{self.name} HUD".lower()
            found = []
            win32gui.EnumWindows(lambda h, _: found.append(h) if want in win32gui.GetWindowText(h).lower()
                                 and win32gui.IsWindowVisible(h) else None, None)
            if found:
                h = found[0]
                if win32gui.IsIconic(h):
                    win32gui.ShowWindow(h, win32con.SW_RESTORE)
                import win32api

                win32api.keybd_event(0x12, 0, 0, 0)          # Alt: lets Windows hand over the focus
                win32api.keybd_event(0x12, 0, 2, 0)
                win32gui.SetForegroundWindow(h)
                return
        except Exception as e:
            log.warning("couldn't bring the HUD to the front: %s", e)
        if self.hud_url:
            from .appwindow import open_hud

            open_hud(self.hud_url, self.app_window)

    # ---- dragging (position remembered)
    def _drag_start(self, e) -> None:
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag(self, e) -> None:
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _drag_end(self, e) -> None:
        try:
            POS_PATH.parent.mkdir(parents=True, exist_ok=True)
            POS_PATH.write_text(json.dumps({"x": self.root.winfo_x(), "y": self.root.winfo_y()}), encoding="utf-8")
        except OSError:
            pass

    def _load_pos(self, w: int, h: int) -> tuple[int, int]:
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        vx, vy = self.root.winfo_vrootx(), self.root.winfo_vrooty()
        vw, vh = max(sw, self.root.winfo_vrootwidth()), max(sh, self.root.winfo_vrootheight())
        try:
            p = json.loads(POS_PATH.read_text(encoding="utf-8"))
            x, y = int(p["x"]), int(p["y"])
            if vx - w // 2 <= x <= vx + vw - w // 2 and vy <= y <= vy + vh - h // 2:   # still on a screen
                return x, y
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return sw - w - self.px(24), sh - h - self.px(72)


def start(cfg, ctl, hub, url: str) -> MiniHud | None:
    """Start the mini window for a voice session ([hud] mini_window = false turns it off)."""
    if not cfg.raw.get("hud", {}).get("mini_window", True):
        return None
    from .appwindow import wanted

    m = MiniHud(ctl, hub, cfg.assistant.name, url)
    m.app_window = wanted(cfg)
    m.start()
    return m

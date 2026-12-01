"""A small always-on-top status orb (Tkinter, no extra dependencies).

States: idle, listening, thinking, speaking, error.
Drag it with the mouse; right-click to quit.
"""

from __future__ import annotations

import queue
import tkinter as tk

COLORS = {
    "idle": ("#1f3b57", "#5aa9e6"),
    "listening": ("#0b4f6c", "#22d3ee"),
    "thinking": ("#5c3d00", "#fbbf24"),
    "speaking": ("#064e3b", "#34d399"),
    "error": ("#5b0f0f", "#f87171"),
}
LABELS = {"idle": "Standing by", "listening": "Listening", "thinking": "Thinking",
          "speaking": "Speaking", "error": "Problem"}


class Overlay:
    def __init__(self, title: str = "Jarvis", on_quit=None):
        self.q: queue.Queue[tuple[str, str]] = queue.Queue()
        self.on_quit = on_quit
        try:  # crisp rendering on high-DPI displays
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        self.root = tk.Tk()
        s = self.s = self.root.winfo_fpixels("1i") / 96.0  # e.g. 1.5 at 150% scaling
        self.root.title(title)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)
        self.root.configure(bg="#0b1220")
        def px(v):
            return int(round(v * s))

        w, h = px(300), px(96)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{sw - w - px(24)}+{sh - h - px(72)}")

        self.canvas = tk.Canvas(self.root, width=px(72), height=px(72), bg="#0b1220", highlightthickness=0)
        self.canvas.place(x=px(12), y=px(12))
        self._ring_box = [px(4), px(4), px(68), px(68)]
        self.ring = self.canvas.create_oval(*self._ring_box, width=px(3), outline="#5aa9e6")
        self.core = self.canvas.create_oval(px(18), px(18), px(54), px(54), width=0, fill="#1f3b57")

        self.state_lbl = tk.Label(self.root, text=title, fg="#e2e8f0", bg="#0b1220",
                                  font=("Segoe UI Semibold", 12), anchor="w")
        self.state_lbl.place(x=px(96), y=px(14), width=px(196))
        self.text_lbl = tk.Label(self.root, text="", fg="#94a3b8", bg="#0b1220",
                                 font=("Segoe UI", 9), anchor="nw", justify="left", wraplength=px(196))
        self.text_lbl.place(x=px(96), y=px(38), width=px(196), height=px(52))

        for wdg in (self.root, self.canvas, self.state_lbl, self.text_lbl):
            wdg.bind("<ButtonPress-1>", self._start_drag)
            wdg.bind("<B1-Motion>", self._drag)
            wdg.bind("<Button-3>", lambda e: self.quit())

        self._pulse = 0
        self._state = "idle"
        self.root.after(50, self._poll)

    # thread-safe entry point
    def set(self, state: str, text: str = "") -> None:
        self.q.put((state, text))

    def _poll(self):
        try:
            while True:
                state, text = self.q.get_nowait()
                if state == "__quit__":
                    self.root.destroy()
                    return
                self._state = state
                fill, ring = COLORS.get(state, COLORS["idle"])
                self.canvas.itemconfigure(self.core, fill=fill)
                self.canvas.itemconfigure(self.ring, outline=ring)
                self.state_lbl.configure(text=LABELS.get(state, state.title()))
                self.text_lbl.configure(text=(text[:110] + "…") if len(text) > 110 else text)
        except queue.Empty:
            pass
        # gentle pulse while active
        if self._state in ("listening", "thinking", "speaking"):
            self._pulse = (self._pulse + 1) % 20
            d = abs(10 - self._pulse) / 10 * 4 * self.s
            x0, y0, x1, y1 = self._ring_box
            self.canvas.coords(self.ring, x0 + d, y0 + d, x1 - d, y1 - d)
        self.root.after(50, self._poll)

    def _start_drag(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def quit(self):
        if self.on_quit:
            self.on_quit()
        self.q.put(("__quit__", ""))

    def close(self):
        self.q.put(("__quit__", ""))

    def run(self):
        self.root.mainloop()

"""Preview gain automation for the selected singer on the written measure."""
import tkinter as tk

import numpy as np

from src.audio.audition import _window
from src.core.scheduler import schedule_segments
from src.ui import studio_theme as style
from src.utils.i18n import _
from src.voice.expression import phrasing
from src.voice.lyrics_synth import VocalPlan


class PhraseCurve(tk.Canvas):
    def __init__(self, parent, theme, book, part, bar, settings):
        super().__init__(parent, bg=style.NAV, height=theme.px(104), width=1, highlightthickness=0)
        self.theme, self.book, self.part = theme, book, part
        self.bar, self.settings = bar, settings
        self.plan = None
        self.bind("<Configure>", self.draw)

    def draw(self, event=None):
        if not self.winfo_ismapped():
            return
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        p, font = self.theme.px, self.theme.font(12)
        if w < p(160) or h < p(50):
            return
        if self.plan is None:
            self.segments = schedule_segments(self.book.score)
            self.plan = VocalPlan(self.book.score, self.segments, 44100)
            self.tracks = self.plan.synthv_tracks()
        try:
            n = int(self.bar.get())
            if not 1 <= n <= len(self.book.bars):
                return
            start, end, _lead, _length = _window(self.book.score, self.segments, self.plan, self.book.bars[n-1], False)
        except ValueError:
            return
        a, b = start / self.plan.sample_rate, end / self.plan.sample_rate
        if a >= b:
            return
        self.create_text(p(8), p(13), text=_("乐句力度") + "  ·  dB", fill=style.MINT, anchor="w", font=font)
        center = (h+p(12)) / 2
        left, right = p(33), w-p(10)
        scale = (h-p(43)) / 6
        for db in (-3, 0, 3):
            y = center-db*scale
            self.create_text(left-p(7), y, text=str(db), fill=style.MUTED, anchor="e", font=font)
            self.create_line(left, y, right, y, fill=style.EDGE if db else style.MUTED)
        found = False
        for track in self.tracks:
            if track.part != self.part:
                continue
            words = [(max(t, a), min(t+d, b), word) for t, d, key, word, gain in track.notes
                     if key is not None and gain and t < b-.00001 and t+d > a+.00001]
            if not words:
                continue
            points = phrasing(track.notes, self.settings()).gain
            for u, v, word in words:
                x0, x1 = (left + (t-a)/(b-a)*(right-left) for t in (u, v))
                color = style.LILAC if found else style.MINT
                if not found and x1-x0 >= p(14):
                    self.create_text((x0+x1)/2, h-p(9), text=word[:max(1, int((x1-x0)/p(13)))],
                                     fill=style.TEXT, font=font)
                time = np.linspace(u, v, 48, endpoint=False)
                data = np.interp(time, *zip(*points)) if points else np.zeros(len(time))
                xy = np.column_stack((left + (time-a)/(b-a)*(right-left), center - scale * np.clip(data, -3, 3)))
                self.create_line(*xy.ravel().tolist(), width=p(2), fill=color)
            found = True
        if not found:
            self.create_text(right, p(13), text=_("本小节没有 SynthV 歌声"), fill=style.MUTED, font=font, anchor="e")

    def destroy(self):
        super().destroy()
        self.settings = self.book = self.plan = self.bar = None

"""Relative spectral power and stereo balance for a rendered excerpt."""
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from src.audio.spectrum import BANDS
from src.ui import studio_theme as style
from src.utils.i18n import _


class SpectrumPanel(ttk.Frame):
    def __init__(self, parent, theme, run):
        super().__init__(parent)
        self.theme = theme
        self.path = ""
        self.mix = self.target = None
        p = theme.px
        inputs = ttk.Frame(self)
        inputs.pack(fill="x", pady=(0, p(8)))
        ttk.Button(inputs, text=_("选择参考音频"), width=0, command=self.select).pack(side="left")
        self.file = ttk.Label(inputs, text=_("可选 · WAV / M4A / MP3 / FLAC"), width=1,
                              style="Small.TLabel")
        self.file.pack(side="left", fill="x", expand=True, padx=p(7))
        self.clear_btn = ttk.Button(inputs, text="×", style="Quiet.TButton", width=2, command=self.clear)
        self.clear_btn.pack(side="left")
        ttk.Label(inputs, text=_("偏移 (秒)"), style="Small.TLabel").pack(side="left", padx=p(6))
        self.offset = tk.StringVar(value="0")
        ttk.Spinbox(inputs, textvariable=self.offset, from_=-600, to=600, width=7,
                    increment=.01, format="%.3f", font=theme.ui).pack(side="left")
        self.offset.trace_add("write", lambda *args: self.invalidate_reference())
        footer = ttk.Frame(self)
        footer.pack(side="bottom", fill="x", pady=(p(8), 0))
        self.buttons = []
        for title, scope in [(_("分析片段"), "measure"), (_("分析单轨"), "track"), (_("分析整曲"), "whole")]:
            btn = ttk.Button(footer, text=title, command=lambda s=scope: run(s), width=0)
            btn.pack(side="left", padx=(0, p(6)))
            self.buttons.append(btn)
        self.scope = ttk.Label(footer, text="", anchor="e", style="Small.TLabel", width=1)
        self.scope.pack(side="right", expand=True, fill="x")
        self.canvas = tk.Canvas(self, bg=style.NAV, width=1, height=1, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.draw)

    def select(self):
        path = filedialog.askopenfilename(
            parent=self, title=_("选择参考音频"),
            filetypes=[(_("音频"), "*.wav *.mp3 *.m4a *.flac *.aac *.ogg *.opus *.aiff")],
        )
        if path:
            self.path = path
            self.file.config(text=Path(path).name)
            self.invalidate_reference()

    def clear(self):
        self.path = ""
        self.file.config(text=_("可选 · WAV / M4A / MP3 / FLAC"))
        self.invalidate_reference()

    def invalidate_reference(self):
        self.target = None
        self.draw()

    def reset(self, title=""):
        self.mix = self.target = None
        self.scope.config(text=title)
        self.draw()

    def draw(self, event=None):
        canvas, p = self.canvas, self.theme.px
        canvas.delete("all")
        w, h = canvas.winfo_width(), canvas.winfo_height()
        if w < 20 or h < 20:
            return
        if not self.mix:
            for dy, s, col in [
                (-14, _("选择分析范围，查看七个频段的能量占比"), style.TEXT),
                (12, _("参考音频按同一时段对齐，音量差不会改变占比"), style.MUTED),
            ]:
                canvas.create_text(w/2, h/2+dy*self.theme.scale, text=s, font=self.theme.ui, fill=col)
            return
        font = self.theme.font(12 if w > p(525) else 11)
        lanes = [(self.mix, style.MINT, _("混音"))]
        if self.target:
            lanes.append((self.target, style.LILAC, _("参考")))
        for j, (data, color, label) in enumerate(lanes):
            line = (f"●  {label}    {data.seconds:.2f} s     " + _("峰值") +
                    f"  {data.peak:.1f} dBFS     RMS  {data.rms:.1f} dBFS     " +
                    _("侧声道") + f"  {data.side:.1f}%")
            canvas.create_text(p(12), p(16 + 21*j), anchor="w", text=line, fill=color, font=font)
        x0, y0 = p(39), p(23 + 21 * len(lanes))
        step, bottom = (w-x0-p(5)) / len(BANDS), h-p(27)
        if bottom < y0+p(40):
            return
        for db in (0, -10, -20, -30, -40):
            y = y0 - (bottom-y0)*db/40
            canvas.create_line(x0, y, w-p(6), y, fill=style.EDGE)
            canvas.create_text(x0-p(6), y, text=db, anchor="e", fill=style.MUTED, font=font)
        canvas.create_text(x0-p(6), h-p(13), text="Hz", fill=style.MUTED, anchor="e", font=font)
        for i, name in enumerate(BANDS):
            center = x0 + (i+.5)*step
            canvas.create_text(center, h-p(13), text=name, fill=style.TEXT, font=font)
            for j, (data, color, _label) in enumerate(lanes):
                x = center + (j-(len(lanes)-1)/2)*step*.37
                db = data.bands[i]
                y = y0 - min(0, max(-40, db)) * (bottom-y0)/40
                if y < bottom:
                    canvas.create_rectangle(x-step*.135, y, x+step*.135, bottom, fill=color, outline="")
                places = 1 if (len(lanes) == 1 or step >= p(94)) else 0
                digits = f"{db:.{places}f}".replace("-", "−") if db > -40 else "≤−40"
                if db > -40 or len(lanes) == 1:
                    canvas.create_text(x, y-p(9), text=digits, font=font, fill=color)

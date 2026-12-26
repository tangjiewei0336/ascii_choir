"""Non-destructive per-part mixing and phrase controls for the active document."""
from dataclasses import replace
import math
from queue import SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import ttk

from src.audio.mix_preview import Preview, preview_mix
from src.core.mix import GUITARS, GUITAR_SOURCES, LIMITS, PRESETS, STYLES, MixSettings, track_roles
from src.instruments.instrument_dialog import INSTRUMENT_DISPLAY_NAMES
from src.instruments.instrument_registry import guitar_bank_available
from src.ui import studio_theme as style
from src.ui.mix_spectrum import SpectrumPanel
from src.ui.phrase_curve import PhraseCurve
from src.utils.i18n import _

_MIX = ("gain", "pan", "width", "send", "low", "mid", "high", "comp")
_FIELDS = {
    "gain": ("增益", "dB"), "pan": ("声像", "L / R"), "width": ("宽度", "%"),
    "send": ("混响发送", "%"), "comp": ("压缩", "%"),
    "low": ("低频 150 Hz", "dB"), "mid": ("中频 1 kHz", "dB"), "high": ("高频 6 kHz", "dB"),
    "attack": ("起音", "ms"), "release": ("尾音", "ms"), "humanize": ("力度变化", "%"),
    "strum": ("和弦错落", "ms"), "drive": ("音箱驱动", "%"), "tone": ("拨弦亮度", "dB"),
    "palm": ("掌根闷音", "%"),
    "body": ("低音补强", "%"), "kick": ("底鼓", "dB"), "snare": ("军鼓", "dB"),
    "cymbal": ("镲片", "dB"), "tom": ("通鼓", "dB"), "expression": ("演唱表现力", "%"),
    "sustain": ("长音保持", "%"),
    "perc": ("其他打击乐", "dB"),
}


def _performance(roles, guitar_source=None):
    if roles == {"vocal"}:
        return ["expression"]
    fields = ["attack", "release", "humanize"]
    if roles - {"drums", "vocal"}:
        fields.append("strum")
    if "guitar_electric" in roles:
        fields += ["drive", "tone"]
    elif "guitar" in roles and guitar_source == "shiny":
        fields.append("tone")
    if guitar_source == "shiny":
        fields.append("palm")
    if "bass_electric" in roles:
        fields.append("body")
    if roles & {"guitar_electric", "bass_electric"}:
        fields.append("sustain")
    if "drums" in roles:
        fields += ["kick", "snare", "cymbal", "tom", "perc"]
    if "vocal" in roles:
        fields.append("expression")
    return fields


class MixerDialog(tk.Toplevel):
    def __init__(self, parent, theme, book, number, part, publish, audition_player):
        super().__init__(parent)
        self.withdraw()
        self.theme, self.book = theme, book
        self.publish, self.audition_player = publish, audition_player
        self.draft = book.score.mix
        self.roles = track_roles(book.score)
        self.parts = sorted(set().union(*self.roles.values()))
        self.part = part if part in self.parts else self.parts[0]
        self._player = self._poll = None
        self._controls = {}
        self._updating = False
        self._version = 0
        self.title(_("混音与演奏") + "  ·  ASCII Choir")
        self.transient(parent)
        self.configure(bg=style.NAV)
        self._build(number)
        self._select(self.part)
        p = theme.px
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(p(990), int(sw * .95)), min(p(630), int(sh * .86))
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.minsize(min(w, p(815)), min(h, p(540)))
        self.geometry(f"{w}x{h}+{max(0, min(x, sw-w))}+{max(0, min(y, sh-h-p(60)))}")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Control-Return>", self.save)
        self.bind("<Control-s>", self.save)
        self.bind("<F5>", lambda e: self.run("listen"))
        self.deiconify()
        self.grab_set()
        style._title_bar(self)

    def _build(self, number):
        p = self.theme.px
        nav = tk.Frame(self, bg=style.NAV, padx=p(16), pady=p(10))
        nav.pack(fill="x")
        tk.Label(nav, text=_("混音与演奏"), font=self.theme.font(18, "bold"),
                 bg=style.NAV, fg=style.TEXT).pack(side="left")
        self.preset = ttk.Combobox(nav, width=21, state="readonly", font=self.theme.ui, values=(
            _("C · 乐队演奏"), _("B · 乐队混音"), _("经典 · 原始播放"),
        ))
        self.preset.current(PRESETS.index(self.draft.preset))
        self.preset.pack(side="right")
        self.preset.bind("<<ComboboxSelected>>", self._preset)
        tk.Label(nav, text=_("整曲预设"), bg=style.NAV, fg=style.MUTED,
                 font=self.theme.small).pack(side="right", padx=p(9))
        ttk.Button(nav, text=_("重置全部音轨"), width=0, style="Nav.TButton",
                   command=self._reset_all).pack(side="right", padx=p(8))
        self._footer(number)
        main = tk.Frame(self, bg=style.NAV)
        main.pack(expand=True, fill="both")
        tracks = tk.Frame(main, bg=style.SURFACE)
        tracks.pack(side="left", fill="y")
        s = ttk.Style(self)
        s.configure("Mix.Treeview", background=style.SURFACE, fieldbackground=style.SURFACE,
                    foreground=style.TEXT, rowheight=p(34), font=self.theme.small, borderwidth=0)
        s.map("Mix.Treeview", background=[("selected", style.ACTIVE)], foreground=[("selected", style.MINT)])
        s.configure("Mix.Treeview.Heading", background=style.PANEL, foreground=style.MUTED,
                    font=self.theme.small, padding=(0, p(6)))
        self.tracks = ttk.Treeview(tracks, show="headings", columns=("part", "db", "pan", "state"),
                                   height=1, style="Mix.Treeview", selectmode="browse")
        for key, title, width in [("part", _("音轨"), 120), ("db", "dB", 54),
                                  ("pan", _("声像"), 50), ("state", "M/S", 42)]:
            self.tracks.column(key, width=p(width), minwidth=p(25), stretch=False,
                               anchor="w" if key == "part" else "center")
            self.tracks.heading(key, text=title)
        scroll = style.Scrollbar(tracks, orient="vertical", command=self.tracks.yview)
        scroll.pack(side="right", fill="y")
        self.tracks.configure(yscrollcommand=scroll.set)
        self.tracks.pack(side="left", fill="both", expand=True)
        self.tracks.tag_configure("quiet", foreground=style.MUTED)
        for part in self.parts:
            self.tracks.insert("", "end", iid=str(part))
            self._row(part)
        self.tracks.bind("<<TreeviewSelect>>", self._switch)
        sheet = ttk.Frame(main, padding=(p(15), p(9), p(15), p(9)))
        sheet.pack(side="left", fill="both", expand=True, padx=(p(2), 0))
        heading = ttk.Frame(sheet)
        heading.pack(fill="x", pady=(0, p(7)))
        self.track_title = ttk.Label(heading, width=1, font=self.theme.strong, foreground=style.MINT)
        self.track_title.pack(side="left", expand=True, fill="x")
        self.mute, self.solo = tk.BooleanVar(), tk.BooleanVar()
        for title, variable, key in [(_("静音"), self.mute, "mute"), (_("独奏"), self.solo, "solo")]:
            ttk.Checkbutton(heading, text=title, variable=variable,
                            command=lambda k=key, v=variable: self._set(k, v.get())).pack(side="left", padx=p(7))
        ttk.Button(heading, text=_("重置本轨"), width=0, command=self._reset).pack(side="right", padx=(p(9), 0))
        s.configure("Mix.TNotebook", tabmargins=0, borderwidth=0)
        s.configure("Mix.TNotebook.Tab", padding=(p(17), p(7)), font=self.theme.ui)
        s.map("Mix.TNotebook.Tab", background=[("selected", style.ACTIVE), ("!selected", style.SURFACE)],
              padding=[("selected", (p(17), p(7))), ("!selected", (p(17), p(7)))],
              foreground=[("selected", style.MINT), ("!selected", style.MUTED)])
        self.tabs = ttk.Notebook(sheet, style="Mix.TNotebook", width=1, height=1)
        self.tabs.pack(fill="both", expand=True)
        self.mix_tab, self.play_tab = ttk.Frame(self.tabs), ttk.Frame(self.tabs)
        self.spectrum = SpectrumPanel(self.tabs, self.theme, self.run)
        for page, name in [(self.mix_tab, _("混音")), (self.play_tab, _("演奏")), (self.spectrum, _("频谱对照"))]:
            self.tabs.add(page, text=name, padding=(0, p(10), 0, 0))

    def _footer(self, number):
        p = self.theme.px
        actions = tk.Frame(self, bg=style.NAV, padx=p(14), pady=p(10))
        actions.pack(side="bottom", fill="x")
        self.apply = ttk.Button(actions, text=_("写入"), width=6, command=self.save, style="Play.TButton")
        self.apply.pack(side="right")
        ttk.Button(actions, text=_("取消"), width=0, style="Nav.TButton",
                   command=self.destroy).pack(side="right", padx=p(7))
        tk.Label(actions, text=_("小节"), font=self.theme.small,
                 bg=style.NAV, fg=style.MUTED).pack(side="left")
        self.bar = tk.StringVar(value=str(number))
        self.neighbors = tk.BooleanVar(value=True)
        ttk.Spinbox(actions, from_=1, to=len(self.book.bars), textvariable=self.bar, width=5,
                    font=self.theme.ui).pack(side="left", padx=p(7))
        ttk.Checkbutton(actions, text=_("含相邻小节"), variable=self.neighbors).pack(side="left", padx=(0, p(10)))
        self.buttons = []
        for label, action in [(_("试听合奏") + "  F5", "listen"), (_("试听本轨"), "solo")]:
            button = ttk.Button(actions, text=label, width=0, command=lambda s=action: self.run(s))
            button.pack(side="left", padx=p(3))
            self.buttons.append(button)
        self.stop = ttk.Button(actions, text=_("停止"), width=0, command=self._stop, state="disabled")
        self.stop.pack(side="left", padx=p(3))
        self.status = tk.Label(self, anchor="w", width=1, bg=style.SURFACE, font=self.theme.small,
                               fg=style.MUTED, padx=p(14), pady=p(6))
        self.status.pack(side="bottom", fill="x")
        for var in (self.bar, self.neighbors):
            var.trace_add("write", lambda *args: self._invalidate())

    def _roles(self, part):
        return {role for role, parts in self.roles.items() if part in parts}

    def _track_name(self, part):
        sounds = [_("人声") if role == "vocal" else _(INSTRUMENT_DISPLAY_NAMES.get(role, role))
                  for role in sorted(self._roles(part))]
        return f"P{part}   " + (self.book.names.get(part) or " / ".join(sounds))

    def _settings(self, part, mix=None, field=None):
        roles = self._roles(part)
        guitar_role = "guitar_electric" if "guitar_electric" in roles else "guitar"
        special = {"drive": "guitar_electric", "tone": guitar_role, "guitar": guitar_role,
                   "expression": "vocal", "body": "bass_electric", "style": "vocal",
                   "kick": "drums", "snare": "drums", "cymbal": "drums", "tom": "drums", "perc": "drums"}
        role = special.get(field, "vocal" if "vocal" in roles else sorted(roles)[0])
        return (mix or self.draft).resolve(part, role, self.roles.get(role, []))

    def _row(self, part):
        opt = self._settings(part)
        position = ("L" if opt.pan < 0 else "R") + f"{abs(opt.pan):g}" if opt.pan else "·"
        state = "M" if opt.mute else "S" if opt.solo else ""
        level = f"{opt.gain:+g}".replace("-", "−") if opt.gain else "0"
        self.tracks.item(str(part), values=(self._track_name(part), level, position, state),
                         tags=() if self.draft.audible(part, active=self.parts) else ("quiet",))

    def _switch(self, event):
        selected = self.tracks.selection()
        if selected and int(selected[0]) != self.part:
            if self._commit():
                self._select(int(selected[0]))
            else:
                self.tracks.selection_set(str(self.part))

    def _select(self, part):
        self.part = part
        self.tracks.selection_set(str(part))
        self.tracks.see(str(part))
        self.track_title.config(text=self._track_name(part))
        opt = self._settings(part)
        self.mute.set(opt.mute)
        self.solo.set(opt.solo)
        self._controls.clear()
        self._build_fields(self.mix_tab, _MIX)
        roles = self._roles(part)
        source = self._settings(part, field="guitar").guitar if roles.intersection(GUITARS) else None
        self._build_fields(self.play_tab, _performance(roles, source), source)
        self._invalidate()

    def _build_fields(self, page, fields, guitar_source=None):
        p = self.theme.px
        for widget in page.winfo_children():
            widget.destroy()
        if guitar_source:
            sources = ttk.Frame(page)
            sources.pack(fill="x", pady=p(7))
            ttk.Label(sources, text=_("吉他音源")).pack(side="left")
            box = ttk.Combobox(sources, values=(_("实录 · Shinyguitar"), _("原版吉他")),
                               state="readonly", font=self.theme.ui, width=24)
            box.pack(side="left", padx=p(14))
            box.current(GUITAR_SOURCES.index(guitar_source))
            box.bind("<<ComboboxSelected>>", self._guitar_changed)
        vocal = "expression" in fields
        if vocal:
            modes = ttk.Frame(page)
            modes.pack(fill="x", pady=p(7))
            ttk.Label(modes, text=_("演唱风格")).pack(side="left")
            box = ttk.Combobox(modes, values=(_("自动"), _("轻柔"), _("明亮"), _("有力"), _("平直")),
                               state="readonly", font=self.theme.ui, width=13)
            box.pack(side="left", padx=p(14))
            box.current(STYLES.index(self._settings(self.part).style))
            box.bind("<<ComboboxSelected>>", lambda e: self._set("style", STYLES[box.current()]))
        if vocal:
            hint = _("按音域、乐句和歌词调整力度与明亮度。更新音高、张力和气声需重新导出 SVP 并导入分轨。")
            if fields == ["expression"]:
                self._voice_tools(page)
        elif self.draft.preset == "classic":
            hint = _("经典预设清空全部单轨调整后使用原始单声道引擎。")
        else:
            hint = _("双击参数名恢复预设值。切换预设会保留已修改的参数。")
        if guitar_source == "shiny" and any(
                not guitar_bank_available(inst) for inst in self._roles(self.part).intersection(GUITARS)):
            hint = _("未找到完整的实录音源，缺少录音的吉他将使用原版。请检查 sound_library/shinyguitar。")
        info = ttk.Label(page, text=hint, style="Small.TLabel", wraplength=p(460))
        info.pack(side="bottom", anchor="w", fill="x", pady=(p(4), 0))
        info.bind("<Configure>", lambda e: info.configure(wraplength=max(p(220), e.width-p(2))))
        body = ttk.Frame(page)
        body.pack(fill="both", expand=fields != ["expression"])
        body.columnconfigure((0, 1), weight=1, uniform="control")
        for i, key in enumerate(fields):
            row, col = divmod(i, 2)
            body.rowconfigure(row, weight=1)
            panel = tk.Frame(body, bg=style.SURFACE, padx=p(9), pady=p(4))
            panel.grid(row=row, column=col, padx=(0, p(5)) if not col else (p(5), 0),
                       pady=p(3), sticky="nsew")
            self._control(panel, key)
        if fields == ["expression"]:
            self.curve = PhraseCurve(page, self.theme, self.book, self.part, self.bar,
                                     lambda: self._settings(self.part))
            self.curve.pack(fill="both", expand=True, pady=p(5))

    def _voice_tools(self, page):
        p = self.theme.px
        section = tk.Frame(page, bg=style.SURFACE, padx=p(10), pady=p(9))
        section.pack(side="bottom", fill="x", pady=p(8))
        head = tk.Frame(section, bg=style.SURFACE)
        head.pack(fill="x")
        tk.Label(head, text=_("本地人声检查"), font=self.theme.strong, bg=style.SURFACE,
                 fg=style.TEXT).pack(side="left")
        self.check_btn = ttk.Button(head, width=0, text=_("检查本轨"), command=lambda: self.run("voice"))
        self.check_btn.pack(side="right")
        self.voice_result = tk.Label(
            section, text=_("分析导入的 SV 分轨，标记疑似静音和持续偏音的小节。不会修改音符。"),
            font=self.theme.small, bg=style.SURFACE, fg=style.MUTED, justify="left", anchor="w",
            wraplength=p(470),
        )
        self.voice_result.pack(fill="x", pady=(p(6), 0))

    def _show_voice(self, checks):
        lines = []
        for track, stats, bars in checks:
            summary = f"{track.voice}    " + _("可测音符") + f"  {stats.voiced}/{stats.total}"
            if stats.median_abs_cents is not None:
                summary += "    " + _("音高绝对偏差中位数") + f"  {stats.median_abs_cents:.1f} ct"
            lines.append(summary)
            if not stats.flagged:
                lines.append(_("未发现明显静音或稳定偏音。气声、短音和发音仍需另行判断。"))
            else:
                items = []
                for flag, bar in zip(stats.flagged[:8], bars):
                    value = _("静音") if flag.cents is None else f"{flag.cents:+.0f} ct"
                    items.append(f"{bar} · {flag.word} ({value})")
                lines.append(_("建议复听的小节") + f" ({len(bars)})   " + "   ".join(items))
        self.voice_result.configure(text="\n".join(lines))
        self._status(_("检查完成。音高偏差的单位为音分，100 音分等于一个半音。"))

    def _control(self, panel, key):
        name, unit = _FIELDS[key]
        lo, hi = LIMITS[key]
        step = .1 if unit == "dB" or key in ("attack", "strum") else 1
        value = getattr(self._settings(self.part, field=key), key)
        entry = tk.StringVar(value=f"{value:g}")
        top = tk.Frame(panel, bg=style.SURFACE)
        top.pack(fill="x")
        label = tk.Label(top, text=_(name), bg=style.SURFACE, font=self.theme.ui, cursor="hand2")
        label.pack(side="left")
        label.bind("<Double-Button-1>", lambda e: self._reset_one(key))
        tk.Label(top, text=unit, bg=style.SURFACE, fg=style.MUTED, font=self.theme.small).pack(
            side="left", padx=self.theme.px(4))
        spin = ttk.Spinbox(top, textvariable=entry, from_=lo, to=hi, increment=step, width=6,
                           font=self.theme.small, justify="right", command=lambda: self._input(key))
        spin.pack(side="right")
        spin.bind("<Return>", lambda e: self._input(key))
        spin.bind("<FocusOut>", lambda e: self._input(key))
        scale = ttk.Scale(panel, from_=lo, to=hi, value=value, style="Mix.Horizontal.TScale")
        scale.pack(fill="x", expand=True)
        scale.configure(command=lambda v: self._slide(key, round(float(v), 1 if step < 1 else 0)))
        self._controls[key] = (entry, scale, label)
        self._highlight(key)

    def _highlight(self, key):
        touched = key in self.draft.tracks.get(self.part, {})
        self._controls[key][2].configure(fg=style.MINT if touched else style.TEXT)

    def _slide(self, key, value):
        if not self._updating:
            self._controls[key][0].set(f"{value:g}")
            self._set(key, value)

    def _input(self, key):
        if key not in self._controls:
            return True
        try:
            value = float(self._controls[key][0].get())
            lo, hi = LIMITS[key]
            if not lo <= value <= hi:
                raise ValueError
        except ValueError:
            self._status(_(_FIELDS[key][0]) + f"   {LIMITS[key][0]} … {LIMITS[key][1]}", True)
            return False
        if value != getattr(self._settings(self.part, field=key), key):
            self._update_control(key, value)
        return True

    def _update_control(self, key, value):
        entry, scale, _label = self._controls[key]
        self._updating = True
        try:
            entry.set(f"{value:g}")
            scale.set(value)
        finally:
            self._updating = False
        self._set(key, value)

    def _commit(self):
        return all(self._input(key) for key in self._controls)

    def _guitar_changed(self, event):
        if not self._commit():
            event.widget.current(GUITAR_SOURCES.index(self._settings(self.part, field="guitar").guitar))
            return
        self._set("guitar", GUITAR_SOURCES[event.widget.current()])
        self._refresh()

    def _default(self, key):
        # A guitar source also selects its attack, release and amp defaults.
        row = self.draft.tracks.get(self.part, {})
        source = {self.part: {"guitar": row["guitar"]}} if "guitar" in row and key != "guitar" else {}
        return getattr(self._settings(self.part, MixSettings(self.draft.preset, source), key), key)

    def _set(self, key, value):
        changes = dict(self.draft.tracks)
        row = changes[self.part] = dict(changes.get(self.part, {}))
        if value == self._default(key):
            row.pop(key, None)
        else:
            row[key] = value
        if not row:
            del changes[self.part]
        if changes == self.draft.tracks:
            return
        self.draft = replace(self.draft, tracks=changes)
        if key in self._controls:
            self._highlight(key)
        for part in self.parts if key in ("mute", "solo") else [self.part]:
            self._row(part)
        self._invalidate()

    def _reset_one(self, key):
        self._update_control(key, self._default(key))

    def _reset(self):
        self.draft = replace(self.draft, tracks={p: v for p, v in self.draft.tracks.items() if p != self.part})
        self._refresh()

    def _reset_all(self):
        self.draft = MixSettings(self.draft.preset)
        self._refresh()

    def _preset(self, event=None):
        if not self._commit():
            self.preset.current(PRESETS.index(self.draft.preset))
            return
        self.draft = replace(self.draft, preset=PRESETS[self.preset.current()])
        self._refresh()

    def _refresh(self):
        for part in self.parts:
            self._row(part)
        self._select(self.part)

    def _status(self, text, error=False):
        self.status.configure(text=text, fg=style.CORAL if error else style.MUTED)

    def _invalidate(self):
        self._version += 1
        self.spectrum.reset()
        if hasattr(self, "curve") and self.curve.winfo_exists():
            self.curve.draw()
        if self._player is None:
            self._status(_("调整仅用于试听，写入后保存到乐谱。"))

    def run(self, action):
        if self._player is not None or not self._commit():
            return
        try:
            n = int(self.bar.get())
            if not 1 <= n <= len(self.book.bars):
                raise ValueError
        except ValueError:
            self._status(_("小节") + f"   1 … {len(self.book.bars)}", True)
            return
        listen = action in ("listen", "solo")
        whole = action == "whole"
        part = self.part if action in ("track", "solo", "voice") else None
        path = "" if listen or action == "voice" else self.spectrum.path
        try:
            offset = float(self.spectrum.offset.get()) if path else 0.
            if not math.isfinite(offset):
                raise ValueError
        except ValueError:
            self._status(_("请输入有效的参考偏移秒数。"), True)
            return
        player = self.audition_player(self.draft.preset)
        if player is None:
            self._status(_("请先停止主窗口播放。"), True)
            return
        self._player = player
        request = Preview(self.book.bars[n-1], part, self.neighbors.get(), listen, whole, path, offset,
                          check_voice=action == "voice")
        score = replace(self.book.score, mix=self.draft)
        self._out = SimpleQueue()
        self._job_version = self._version
        self._job_ref = (self.spectrum.path, self.spectrum.offset.get())
        self._busy(True)
        self._status(_("正在准备音频…"))
        if whole:
            label = _("整曲")
        else:
            span = f"{max(1, n-1)}–{min(len(self.book.bars), n+1)}" if request.neighbors else str(n)
            label = (f"P{part} · " if part is not None else "") + span + " " + _("小节")
        if action == "voice":
            self._status(_("正在检查本地人声分轨…"))
        else:
            self.spectrum.reset(label)
        Thread(target=preview_mix, args=(player, score, request, self._out), daemon=True).start()
        self._poll = self.after(30, self._poll_job)

    def _busy(self, busy):
        for btn in self.buttons + self.spectrum.buttons + [self.apply]:
            btn.configure(state="disabled" if busy else "normal")
        if hasattr(self, "check_btn") and self.check_btn.winfo_exists():
            self.check_btn.configure(state="disabled" if busy else "normal")
        self.stop.configure(state="normal" if busy else "disabled")

    def _poll_job(self):
        self._poll = None
        while not self._out.empty():
            what, value = self._out.get()
            if what == "done":
                self._player = None
                self._busy(False)
                if value:
                    self._status(_("已停止"))
                elif self._job_version != self._version:
                    self._status(_("参数已改变，请重新试听或分析。"))
                return
            if self._job_version != self._version:
                continue
            if what == "progress":
                self._status(value)
            elif what == "playing":
                self._status(_("正在试听…"))
            elif what == "error":
                self._status(value, True)
            elif what == "voice":
                self._show_voice(value)
            elif what == "live":
                self._status(_("联动人声不在本地音频中，导入分轨 WAV 后可分析完整混音。"), True)
            elif what == "mix":
                self.spectrum.mix = value
                self.spectrum.draw()
                self._status(_("峰值") + f"  {value.peak:.1f} dBFS     RMS  {value.rms:.1f} dBFS     " +
                             _("侧声道") + f"  {value.side:.1f}%")
            elif what == "target" and self._job_ref == (self.spectrum.path, self.spectrum.offset.get()):
                self.spectrum.target = value
                self.spectrum.draw()
                if value.seconds + .01 < self.spectrum.mix.seconds:
                    self._status(_("参考文件较短，只分析了可用部分。"), True)
                else:
                    self._status(_("频谱显示各频段占总能量的比例，单位为 dB。"))
        self._poll = self.after(30, self._poll_job)

    def _stop(self):
        if self._player:
            self._player.stop()
            self._status(_("正在停止…"))

    def save(self, event=None):
        if self._player is None and self._commit():
            try:
                self.publish(self.draft)
            except ValueError as error:
                self._status(str(error), True)
            else:
                self.destroy()
        return "break"

    def destroy(self):
        self._stop()
        if self._poll:
            self.after_cancel(self._poll)
        super().destroy()
        self._controls.clear()
        self._player = self.book = self.audition_player = self.publish = None
        self.spectrum.offset = self.neighbors = self.bar = self.mute = self.solo = None

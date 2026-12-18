"""Per-pitch lyric alignment for the current score. All pages share one unsaved draft."""
from dataclasses import replace
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import ttk

from src.audio.audition import play_measure
from src.audio.player import Player
from src.core.parser import ParseError, RestEvent
from src.instruments.instrument_registry import midi_to_note_name
from src.ui import studio_theme as style
from src.ui.measure_editor import _voice_name
from src.utils.bar_editor import BarBook
from src.utils.i18n import _


def _voice_id(text):
    text = text.strip()
    for voice in ("", "sv:teto", "sv:gumi", "teto"):
        if text == _voice_name(voice) or text.lower() == voice:
            return voice
    value = text.upper().removeprefix("VOICEVOX").strip()
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return str(int(value))
    raise ValueError(_("请选择歌手，或输入 VOICEVOX 的数字 ID。"))


def _tone(index):
    return f"{index}  ·  " + _("第 {n} 音").format(n=index + 1)


class LyricEditor(tk.Toplevel):
    """One input per attack. Column addresses are event indices, not syllable counts."""

    def __init__(self, parent, theme, book: BarBook, number, part, publish, *, ref=None,
                 audition_player=Player):
        super().__init__(parent)
        self.withdraw()
        self.theme, self.book, self.publish = theme, book, publish
        self.number, self.part, self.tone = number, part, 0
        self._focus_task = None
        self._make_player = audition_player
        self._player = self._poll = self._playing = None
        self.title(_("配词对齐") + "  ·  ASCII Choir")
        self.transient(parent)
        self.configure(bg=style.NAV)
        self._build()
        self._display(number, part, ref=ref)
        px = theme.px
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(px(956), int(sw * .95))
        h = min(px(604), int(sh * .86))
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.minsize(min(w, px(640)), min(h, px(428)))
        self.geometry(f"{w}x{h}+{max(0, min(x, sw-w))}+{max(0, min(y, sh-h-px(60)))}")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Control-Return>", self.save)
        self.bind("<Control-s>", self.save)
        self.bind("<Alt-Left>", lambda e: self.go(self.number - 1))
        self.bind("<Alt-Right>", lambda e: self.go(self.number + 1))
        self.bind("<F5>", self._listen)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Button-4>", self._wheel)
        self.bind("<Button-5>", self._wheel)
        self.deiconify()
        self.grab_set()
        style._title_bar(self)

    def destroy(self):
        self._stop_listening()
        if self._focus_task:
            self.after_cancel(self._focus_task)
        super().destroy()
        # Release Tcl variables on the UI thread, and detach the draft from its parent book.
        self.words.clear()
        self.singers.clear()
        self.volumes.clear()
        self.neighbors = self.ensemble = None
        self.book = self.publish = self._make_player = None

    def _build(self):
        px = self.theme.px
        nav = tk.Frame(self, bg=style.NAV, padx=px(14), pady=px(10))
        nav.pack(fill=tk.X)
        tk.Label(nav, text=_("配词对齐"), font=self.theme.font(17, "bold"),
                 bg=style.NAV, fg=style.TEXT).pack(side=tk.LEFT)
        self.next = ttk.Button(nav, style="Live.TButton", text="›", width=2, cursor="hand2",
                               command=lambda: self.go(self.number + 1))
        self.next.pack(side=tk.RIGHT)
        tk.Label(nav, text=f"/ {len(self.book.bars)}  " + _("小节"), font=self.theme.ui,
                 bg=style.NAV, fg=style.MUTED).pack(side=tk.RIGHT, padx=px(8))
        self.measure = ttk.Spinbox(nav, from_=1, to=len(self.book.bars), width=5, justify="center",
                                   font=self.theme.ui, command=self._jump)
        self.measure.pack(side=tk.RIGHT)
        self.measure.bind("<Return>", self._jump)
        self.prev = ttk.Button(nav, style="Live.TButton", text="‹", width=2, cursor="hand2",
                               command=lambda: self.go(self.number - 1))
        self.prev.pack(side=tk.RIGHT, padx=px(8))
        self.listen = ttk.Button(nav, text=_("试听本小节") + "  F5", style="Live.TButton", width=0,
                                 cursor="hand2", command=self._listen)
        self.listen.pack(side=tk.LEFT, padx=(px(16), px(8)))
        self.ensemble = tk.BooleanVar(self, False)
        self.neighbors = tk.BooleanVar(self, False)
        for label, value in ((_("合奏"), self.ensemble), (_("含前后小节"), self.neighbors)):
            ttk.Checkbutton(nav, text=label, variable=value, cursor="hand2",
                            command=self._stop_listening).pack(side=tk.LEFT, padx=px(4))

        options = ttk.Frame(self, padding=(px(12), px(8), px(12), px(10)))
        options.pack(fill=tk.X)
        self.target = ttk.Combobox(options, state="readonly", width=1, font=self.theme.ui)
        self.target.bind("<<ComboboxSelected>>", lambda e: self.go(self.number, self.parts[self.target.current()]))
        self.singer = ttk.Combobox(options, width=1, font=self.theme.ui,
                                   values=tuple(_voice_name(v) for v in ("", "sv:teto", "sv:gumi", "teto")))
        self.position = ttk.Combobox(options, state="readonly", width=1, font=self.theme.ui)
        self.position.bind("<<ComboboxSelected>>", lambda e: self._select_tone(self.position.current()))
        self.volume = ttk.Spinbox(options, from_=0, to=150, width=1, font=self.theme.ui)
        for col, (title, widget, weight) in enumerate((
            (_("声部"), self.target, 4), (_("歌手 / VOICEVOX ID"), self.singer, 4),
            (_("和弦音序"), self.position, 3), (_("音量 0–150"), self.volume, 2),
        )):
            options.columnconfigure(col, weight=weight, uniform="params")
            ttk.Label(options, text=title, style="Small.TLabel", anchor="w", width=1).grid(
                row=0, column=col, sticky="ew", padx=px(4), pady=(0, px(3)))
            widget.grid(row=1, column=col, sticky="ew", padx=px(4))
            widget.bind("<MouseWheel>", lambda e: "break")
        self.volume.configure(command=self._badges)
        self.singer.bind("<<ComboboxSelected>>", self._badges)
        for control in (self.singer, self.volume):
            control.bind("<KeyRelease>", self._badges)
            control.bind("<FocusOut>", self._badges)
        self.scope = ttk.Label(options, style="Small.TLabel", anchor="w", width=1)
        self.scope.grid(row=2, column=0, columnspan=4, sticky="ew", padx=px(4), pady=(px(6), 0))

        footer = ttk.Frame(self, padding=(px(14), px(9)))
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        self.apply = ttk.Button(footer, style="Play.TButton", text=_("写入"), width=0,
                                command=self.save, cursor="hand2")
        self.apply.pack(side=tk.RIGHT)
        self.cancel = ttk.Button(footer, style="Quiet.TButton", text=_("取消"), width=0,
                                 command=self.destroy, cursor="hand2")
        self.cancel.pack(side=tk.RIGHT, padx=px(10))
        self.status = ttk.Label(footer, style="Small.TLabel", anchor="w", width=1)
        self.status.pack(fill=tk.X, expand=True, side=tk.LEFT)
        tools = tk.Frame(self, bg=style.SURFACE, padx=px(12), pady=px(7))
        tools.pack(side=tk.BOTTOM, fill=tk.X)
        self.copy = ttk.Button(tools, style="Live.TButton", text=_("用首行补空格"), width=0,
                               command=self.copy_first, cursor="hand2")
        self.copy.pack(side=tk.LEFT, padx=px(3))
        for title, func in (("‹ " + _("左移"), lambda: self.shift(-1)),
                            (_("右移") + " ›", lambda: self.shift(1))):
            ttk.Button(tools, style="Quiet.TButton", text=title, command=func, width=0,
                       cursor="hand2").pack(side=tk.LEFT, padx=px(3))
        ttk.Button(tools, style="Quiet.TButton", text=_("还原本页"), cursor="hand2",
                   command=lambda: self._display(self.number, self.part), width=0).pack(side=tk.RIGHT)
        self.raw = tk.Label(self, bg=style.SURFACE, fg=style.TEXT, anchor="w", width=1,
                            font=("Consolas", -px(17)), padx=px(16), pady=px(8))
        self.raw.pack(fill=tk.X)
        body = tk.Frame(self, bg=style.SURFACE)
        body.pack(fill=tk.BOTH, expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        def canvas(width):
            return tk.Canvas(body, highlightthickness=0, width=width, height=1, bg=style.SURFACE)
        self.labels = canvas(px(140))
        self.grid_view = canvas(1)
        self.labels.grid(row=0, column=0, sticky="nsew")
        self.grid_view.grid(row=0, column=1, sticky="nsew")
        xbar = style.Scrollbar(body, orient=tk.HORIZONTAL, command=self.grid_view.xview)
        ybar = style.Scrollbar(body, orient=tk.VERTICAL, command=self._scroll_y)
        xbar.grid(row=1, column=1, sticky="ew")
        ybar.grid(row=0, column=2, sticky="ns")
        self.grid_view.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        self.grid_view.bind("<Configure>", self._fit)
        self.left = tk.Frame(self.labels, bg=style.SURFACE)
        self.sheet = tk.Frame(self.grid_view, bg=style.SURFACE)
        self.labels.create_window(0, 0, window=self.left, anchor="nw", tags="body")
        self.grid_view.create_window(0, 0, window=self.sheet, anchor="nw", tags="body")
        self.left.columnconfigure(0, weight=1)
        for widget in (self.left, self.sheet):
            widget.rowconfigure(0, minsize=px(27))
        tk.Label(self.left, text=_("起拍"), font=self.theme.small, fg=style.MUTED,
                 bg=style.NAV).grid(row=0, column=0, sticky="nsew")
        self._headers, self._badges_pool, self._cells = [], [], {}

    def _scroll_y(self, *args):
        for view in (self.labels, self.grid_view):
            view.yview(*args)

    def _wheel(self, event):
        amount = -1 if event.num == 4 or event.delta > 0 else 1
        if event.state & 1 or self.grid_view.yview() == (0.0, 1.0):
            self.grid_view.xview_scroll(amount, "units")
        else:
            self._scroll_y("scroll", amount, "units")
        return "break"

    def _fit(self, event=None):
        px = self.theme.px
        width = max(self.grid_view.winfo_width(), len(self.events) * px(76))
        height = px(27) + self.lane_count * px(79)
        for view, w in ((self.labels, px(140)), (self.grid_view, width)):
            view.configure(scrollregion=(0, 0, w, height))
            view.itemconfigure("body", width=w, height=height)

    def _message(self, text, error=False):
        self.status.configure(text=text, foreground=style.CORAL if error else style.MUTED)

    def _display(self, number, part, *, ref=None):
        self._stop_listening()
        px = self.theme.px
        if self._focus_task:
            self.after_cancel(self._focus_task)
        si, bi = self.book.bars[number - 1]
        self.parts = [p for p in range(len(self.book.lines[si])) if (si, p, bi) in self.book.ranges]
        if part not in self.parts:
            part = self.parts[0]
        key = si, part, bi
        self.number, self.part = number, part
        self.measure.set(number)
        self.next.configure(state="normal" if number < len(self.book.bars) else "disabled")
        self.prev.configure(state="normal" if number > 1 else "disabled")
        self.target.configure(values=[f"P{p}  ·  " + (self.book.names.get(p) or _("声部 {n}").format(n=p+1))
                                      for p in self.parts])
        self.target.current(self.parts.index(part))
        self.raw.configure(text="| " + self.book.cell(number, part).melody + " |")
        self.events = self.book.score.sections[si][part].bars[bi].events
        self.phrases = self.book.phrases(number, part)
        self.lane_count = len(self.book.lanes[key])
        self.position.configure(values=[_tone(i) for i in range(self.lane_count)])
        self.fields, self.words, self.owners, self.badges = {}, {}, {}, {}
        self.singers, self.volumes = [], []
        self.active = -1
        for i, phrase in enumerate(self.phrases):
            self.singers.append(tk.StringVar(self, _voice_name(phrase.voice)))
            self.volumes.append(tk.StringVar(self, str(phrase.volume)))
            for event, word in zip(phrase.events, phrase.words):
                address = phrase.melody, event
                self.owners[address] = i
                self.words[address] = tk.StringVar(self, word)
        for view in (self.labels, self.grid_view):
            view.xview_moveto(0)
            view.yview_moveto(0)
        # Keep the native fields alive while paging through the song. Their text
        # variables belong to the current page, so cancelled drafts cannot leak.
        for (tone, j), (box, *_unused) in self._cells.items():
            if tone >= self.lane_count or j >= len(self.events):
                box.grid_remove()
        for tone, badge in enumerate(self._badges_pool):
            if tone >= self.lane_count:
                badge.grid_remove()
                for widget in (self.left, self.sheet):
                    widget.rowconfigure(tone+1, minsize=0)
        for j in range(len(self.events), len(self._headers)):
            self._headers[j].grid_remove()
            self.sheet.columnconfigure(j, weight=0, uniform="")
        beat = 1
        for j, ev in enumerate(self.events):
            if j == len(self._headers):
                self._headers.append(tk.Label(self.sheet, width=1, font=self.theme.small, bg=style.NAV))
            header = self._headers[j]
            if not header.winfo_manager():
                self.sheet.columnconfigure(j, weight=1, uniform="events")
                header.grid(row=0, column=j, sticky="nsew")
            header.configure(text=f"{beat:.3f}".rstrip("0").rstrip("."),
                             fg=style.MINT if abs(beat - round(beat)) < .0001 else style.MUTED)
            beat += ev.duration_beats
        for tone, lane in enumerate(self.book.lanes[key]):
            if tone == len(self._badges_pool):
                badge = tk.Label(self.left, width=1, font=self.theme.small, cursor="hand2",
                                 justify="left", anchor="w", padx=px(10))
                badge.bind("<Button-1>", lambda e, m=tone: self._select_tone(m))
                self._badges_pool.append(badge)
            badge = self.badges[tone] = self._badges_pool[tone]
            if not badge.winfo_manager():
                for widget in (self.left, self.sheet):
                    widget.rowconfigure(tone+1, minsize=px(79))
                badge.grid(row=tone+1, column=0, sticky="nsew", padx=(px(6), px(3)), pady=px(2))
            slots = {slot.event: slot for slot in lane}
            for j, ev in enumerate(self.events):
                self._make_cell(tone, j, ev, slots.get(j))
        self._fit()
        first = next((i for i, ph in enumerate(self.phrases) if ref and ph.ref == ref), None)
        if first is None:
            tone = min(self.tone, self.lane_count - 1)
            first = next(i for i, ph in enumerate(self.phrases) if ph.melody == tone)
        self._select(first)
        self._message(_("Tab 换格，上下键换和弦音。可粘贴用 / 分隔的歌词。") if self.fields
                      else _("本小节没有需要配词的起音。"))
        self._focus_task = self.after_idle(self._focus_phrase, first)

    def _make_cell(self, tone, index, event, slot):
        px = self.theme.px
        address = tone, index
        if address not in self._cells:
            box = tk.Frame(self.sheet, width=1, height=1)
            box.pack_propagate(False)
            pitch = tk.Label(box, font=self.theme.strong, fg=style.LILAC, bg=style.PANEL)
            hint = tk.Label(box, font=self.theme.small, fg=style.MUTED)
            field = ttk.Entry(box, justify="center", font=self.theme.font(16), width=1)
            field.bind("<FocusIn>", lambda e: self._focus_cell(address))
            field.bind("<<Paste>>", lambda e: self._paste(address))
            field.bind("<Up>", lambda e: self._vertical(address, -1))
            field.bind("<Down>", lambda e: self._vertical(address, 1))
            field.bind("<Return>", lambda e: self._advance(address))
            field.bind("<Tab>", lambda e: self._tab(address, 1))
            field.bind("<Shift-Tab>", lambda e: self._tab(address, -1))
            field.bind("<Control-Return>", self.save)
            self._cells[address] = box, pitch, hint, field
        box, pitch, hint, field = self._cells[address]
        if not box.winfo_manager():
            box.grid(row=tone+1, column=index, padx=px(2), pady=px(2), sticky="nsew")
        box.configure(bg=style.PANEL if slot else style.NAV)
        if slot:
            pitch.configure(text=midi_to_note_name(slot.midi))
            if not pitch.winfo_manager():
                pitch.pack(side=tk.TOP, pady=(px(6), px(3)))
        else:
            pitch.pack_forget()
        if address in self.words:
            hint.pack_forget()
            self.fields[address] = field
            field.configure(textvariable=self.words[address])
            field.selection_clear()
            field.xview_moveto(0)
            if not field.winfo_manager():
                field.pack(fill=tk.X, padx=px(5))
        else:
            field.pack_forget()
            hint.pack_forget()
            if slot:
                text = _("延音") if slot.continuation else slot.text
            else:
                text = _("休止") if not tone and isinstance(event, RestEvent) else "—"
            hint.configure(text=text, bg=style.PANEL if slot else style.NAV)
            hint.pack(expand=not slot)

    def _select(self, index):
        self.active = index
        phrase = self.phrases[index]
        self.tone = phrase.melody
        self.position.current(self.tone)
        state = "normal" if phrase.events or phrase.ref else "disabled"
        self.singer.configure(textvariable=self.singers[index], state=state)
        self.volume.configure(textvariable=self.volumes[index], state=state)
        self.copy.configure(state="normal" if self.tone and phrase.events else "disabled")
        match = self.book.commands.get(phrase.ref)
        if match:
            line = self.book.source.count("\n", 0, match.start()) + 1
            hint = _("歌手和音量作用于第 {line} 行的整条歌词指令。").format(line=line)
        else:
            hint = _("按和弦的书写顺序从 0 编号。空格留作静音，不移动后面的词。")
        self.scope.configure(text=hint)
        self._badges()

    def _badges(self, event=None):
        for tone, label in self.badges.items():
            selected = tone == self.tone
            i = self.active if selected else next(i for i, p in enumerate(self.phrases) if p.melody == tone)
            text = self.singers[i].get() or _voice_name("")
            suffix = f"{text}  {self.volumes[i].get()}%"
            if sum(p.melody == tone for p in self.phrases) > 1:
                suffix = "• " + suffix
            label.configure(text=_tone(tone) + "\n" + suffix,
                            bg=style.ACTIVE if selected else style.PANEL,
                            fg=style.MINT if selected else style.MUTED)

    def _focus_phrase(self, index):
        if not self.winfo_exists() or index != self.active:
            return
        phrase = self.phrases[index]
        if phrase.events:
            self.fields[phrase.melody, phrase.events[0]].focus_set()
        else:
            self.target.focus_set()

    def _select_tone(self, tone):
        index = next(i for i, p in enumerate(self.phrases) if p.melody == tone)
        self._select(index)
        self._focus_phrase(index)

    def _focus_cell(self, address):
        # Windows can deliver FocusIn for the previous page after its last field
        # has been hidden (for example when going from a chord to a single note).
        if address not in self.fields:
            return
        index = self.owners[address]
        if index != self.active:
            self._select(index)
        box = self.fields[address].master
        view = self.grid_view
        left, top = view.canvasx(0), view.canvasy(0)
        x, y = box.winfo_x(), box.winfo_y()
        if x < left or x + box.winfo_width() > left + view.winfo_width():
            view.xview_moveto(max(0, x - view.winfo_width() // 4) / max(1, box.master.winfo_width()))
        if y < top or y + box.winfo_height() > top + view.winfo_height():
            top = max(y - self.theme.px(27), y + box.winfo_height() - view.winfo_height())
            self._scroll_y("moveto", top / max(1, box.master.winfo_height()))

    def _tab(self, address, step):
        keys = list(self.fields)
        index = keys.index(address) + step
        if 0 <= index < len(keys):
            self.fields[keys[index]].focus_set()
            return "break"

    def _advance(self, address):
        keys = list(self.fields)
        i = keys.index(address)
        if i + 1 < len(keys):
            self.fields[keys[i+1]].focus_set()
        elif self.number < len(self.book.bars):
            self.go(self.number + 1)
        else:
            self.apply.focus_set()
        return "break"

    def _vertical(self, address, step):
        tone, note = address
        field = self.fields.get((tone+step, note))
        if field:
            field.focus_set()
        return "break"

    def _paste(self, address):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return
        return self.paste_words(address, text)

    def paste_words(self, address, text):
        text = text.strip("\r\n ").replace("／", "/").replace("\t", "/")
        if not any(c in text for c in "/\n\r"):
            return
        tone, note = address
        mapping = []
        for row, line in enumerate(text.splitlines(), start=tone):
            words = line.split("/")
            targets = [key for key in self.fields if key[0] == row and key[1] >= note]
            if len(words) > len(targets):
                self._message(_("音节比剩余格数多，请检查分词。"), True)
                return "break"
            mapping.extend(zip(targets, words))
        for key, word in mapping:
            self.words[key].set("" if word.strip() == "_" else word.strip())
        if mapping:
            self.fields[mapping[-1][0]].focus_set()
            self._message(_("已按音符分格。"))
        return "break"

    def copy_first(self):
        # Copy by beat, so a missing pitch midway through a measure never shifts later words.
        for (tone, event), var in self.words.items():
            if tone == self.tone and not var.get().strip() and (0, event) in self.words:
                var.set(self.words[0, event].get())

    def shift(self, step):
        fields = [var for (tone, _event), var in self.words.items() if tone == self.tone]
        values = [var.get().strip() for var in fields]
        if not values:
            return
        if values[0 if step < 0 else -1]:
            self._message(_("移出这一行的音节会丢失，请先空出边缘一格。"), True)
            return
        shifted = values[1:] + [""] if step < 0 else [""] + values[:-1]
        for var, word in zip(fields, shifted):
            var.set(word)
        self._message(_("已移动当前行的歌词。"))

    def _draft_rows(self):
        rows = []
        for i, phrase in enumerate(self.phrases):
            try:
                voice = _voice_id(self.singers[i].get())
                raw = self.volumes[i].get().strip()
                if not raw.isdecimal() or len(raw) > 3 or int(raw) > 150:
                    raise ValueError(_("音量应为 0 到 150 的整数。"))
            except ValueError:
                self._select(i)
                raise
            words = tuple(self.words[phrase.melody, ev].get().strip() for ev in phrase.events)
            rows.append(replace(phrase, voice=voice, volume=int(raw),
                                words=tuple("" if word == "_" else word for word in words)))
        return rows

    def _draft(self):
        return self.book.write_lyrics(self.number, self.part, self._draft_rows())

    def _mark_playing(self, seconds):
        index = None
        if seconds is not None:
            si, _bar = self.book.bars[self.number - 1]
            tempo = self.book.score.section_settings[si].bpm
            beat = seconds * tempo / 60
            for j, event in enumerate(self.events):
                beat -= event.duration_beats
                if beat < 0:
                    index = j
                    break
        if index != self._playing:
            if self._playing is not None:
                self._headers[self._playing].configure(bg=style.NAV)
            if index is not None:
                self._headers[index].configure(bg=style.ACTIVE)
            self._playing = index

    def _stop_listening(self):
        if self._poll is not None:
            self.after_cancel(self._poll)
            self._poll = None
        if self._player is not None:
            self._player.stop()
            self._player = None
            self._mark_playing(None)
            self.listen.configure(text=_("试听本小节") + "  F5")
            self._message("")

    def _listen(self, event=None):
        if self._player is not None:
            self._stop_listening()
            return "break"
        try:
            rows = self._draft_rows()
        except ValueError as error:
            self._message(str(error), True)
            return "break"
        player = self._make_player()
        if player is None:
            self._message(_("请先停止主窗口的播放。"), True)
            return "break"
        self._player = player
        self.listen.configure(text=_("停止试听") + "  F5")
        self._message(_("正在准备试听…"))
        book, number, part = self.book, self.number, self.part
        target = None if self.ensemble.get() else part
        neighbors = self.neighbors.get()
        results = SimpleQueue()

        def run():
            # All Tcl variables stay on the UI thread. This draft is never published.
            try:
                draft = book.write_lyrics(number, part, rows)
                play_measure(player, draft.score, draft.bars[number - 1], target, neighbors,
                             lambda t: results.put(("position", t)))
            except InterruptedError:
                pass
            except Exception as error:
                results.put(("error", str(error)))
                return
            results.put(("done", None))

        def poll():
            self._poll = None
            if self._player is not player:
                return
            while True:
                try:
                    kind, value = results.get_nowait()
                except Empty:
                    self._poll = self.after(22, poll)
                    return
                if kind == "position":
                    self._mark_playing(value)
                    self._message(_("试听中…"))
                else:
                    self._stop_listening()
                    if kind == "error":
                        self._message(value, True)
                    return

        Thread(target=run, name="bar-audition", daemon=True).start()
        self._poll = self.after(20, poll)
        return "break"

    def _jump(self, event=None):
        try:
            n = int(self.measure.get())
        except ValueError:
            n = self.number
        return self.go(n)

    def go(self, number, part=None):
        number = min(len(self.book.bars), max(1, number))
        part = self.part if part is None else part
        self.measure.set(self.number)
        self.target.current(self.parts.index(self.part))
        if (number, part) != (self.number, self.part):
            try:
                self.book = self._draft()
                self._display(number, part)
            except (ValueError, ParseError) as error:
                self._message(str(error), True)
        return "break"

    def save(self, event=None):
        try:
            self.publish(self._draft(), self.number, self.part)
        except (ValueError, ParseError) as error:
            self._message(str(error), True)
            return "break"
        self.destroy()
        return "break"

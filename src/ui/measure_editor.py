"""Edit all parts of one measure, with the adjacent measures as navigation."""
import tkinter as tk
from tkinter import ttk

from src.core.parser import ParseError, VALID_INSTRUMENT_TAGS
from src.instruments.instrument_dialog import INSTRUMENT_DISPLAY_NAMES
from src.ui import studio_theme as style
from src.utils.i18n import _


def _voice_name(voice):
    if voice.isdecimal():
        return f"VOICEVOX {voice}"
    return {"sv:teto": "Teto AI", "sv:gumi": "GUMI AI", "teto": "Teto UTAU"}.get(voice, _("仅标词"))


def _columns(frame, px):
    # Identical proportions on the heading and the independently scrolling rows.
    frame.columnconfigure(0, minsize=px(144))
    for column, weight in ((1, 1), (2, 3), (3, 1)):
        frame.columnconfigure(column, weight=weight, uniform="measures")


class PartRow:
    def __init__(self, editor, index, cell, instrument):
        self.editor = editor
        self.theme, self.part = editor.theme, index
        self.original, self.instrument = cell, instrument
        self.changed = self.loading = False
        self.neighbors = {}
        self.fields, self.inputs, self.pitches = [], [], ()
        self.pool = []
        self.words = list(cell.words) if cell else []
        self.tones = cell.tones if cell else 1
        self.timer = None
        self.show_lyrics = bool(cell and (cell.voice or any(cell.words)))
        self.frame = tk.Frame(editor.table, bg=style.EDGE)
        self.frame.pack(fill=tk.X, pady=(0, 1))
        _columns(self.frame, self.theme.px)
        self._build_name()
        self._neighbor(1, -1)
        self._neighbor(3, 1)
        self._build_cell()
        self.frame.bind("<Destroy>", self._release)

    def _release(self, event):
        self.cancel()
        # Tcl traces retain bound methods even after their entry widgets are gone.
        # Remove them on Tk's thread instead of relying on a worker's GC pass.
        for var in [self.melody, *(cell[2] for cell in self.pool)]:
            for modes, handle in var.trace_info():
                var.trace_remove(modes, handle)
        self.inputs.clear()
        self.pool.clear()
        self.melody = None

    def _build_name(self):
        px = self.theme.px
        left = tk.Frame(self.frame, bg=style.SURFACE, width=1)
        left.grid(row=0, column=0, sticky="nsew")
        left.columnconfigure(1, weight=1)
        self.edge = tk.Frame(left, width=px(3), bg=style.SURFACE)
        self.edge.grid(row=0, column=0, rowspan=3, sticky="ns")
        line = tk.Frame(left, bg=style.SURFACE)
        line.grid(row=0, column=1, sticky="ew", padx=px(7), pady=(px(5), 0))
        tk.Label(line, text=f"P{self.part}", font=self.theme.small, fg=style.MUTED, bg=style.SURFACE,
                 anchor="w").pack(side=tk.LEFT, padx=(0, px(4)))
        self.eye = tk.Button(
            line, relief="flat", bd=0, bg=style.SURFACE, activebackground=style.HOVER,
            cursor="hand2", highlightthickness=0, command=lambda: self.editor.toggle_visibility(self.part),
        )
        self.eye.pack(side=tk.RIGHT)
        self.update_eye()
        self.custom_name = self.editor.book.names.get(self.part, "")
        self.default_name = _("声部 {n}").format(n=self.part + 1)
        self.name_label = tk.Label(
            line, width=1, text=self.custom_name or self.default_name, fg=style.TEXT, bg=style.SURFACE,
            cursor="xterm", font=self.theme.strong, anchor="w",
        )
        self.name_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.name_label.bind("<Button-1>", self.start_name)
        self.name_label.bind("<Enter>", lambda e: self.name_label.config(fg=style.MINT, bg=style.HOVER))
        self.name_label.bind("<Leave>", lambda e: self.name_label.config(fg=style.TEXT, bg=style.SURFACE))
        self.name_entry = None
        voice = self.original.voice if self.original else ""
        self.voices = list(dict.fromkeys(("", "sv:teto", "sv:gumi", "teto", voice)))
        sounds = [_(INSTRUMENT_DISPLAY_NAMES.get(self.instrument, self.instrument))]
        sounds.extend(_voice_name(v) for v in self.voices[1:])
        self.singer = ttk.Combobox(left, state="readonly" if self.original else "disabled",
                                    values=sounds, width=1, font=self.theme.small)
        self.singer.current(self.voices.index(voice))
        self.singer.grid(row=1, column=1, sticky="ew", padx=px(9), pady=(px(3), px(7)))
        self.singer.bind("<<ComboboxSelected>>", self._voice_changed)
        self.singer.bind("<FocusIn>", self.focus)

    def update_eye(self):
        hidden = self.part in self.editor.book.hidden
        icon = self.theme.image("eye_off" if hidden else "eye", 18, style.MUTED if hidden else style.MINT)
        self.eye.configure(image=icon)

    def start_name(self, event=None):
        self.focus()
        if self.name_entry is None:
            self.name_entry = tk.Entry(self.name_label.master, font=self.theme.ui, fg=style.TEXT, bg=style.NAV,
                                       width=1, insertbackground=style.MINT, relief="flat", highlightthickness=1,
                                       highlightcolor=style.MINT)
            self.name_entry.bind("<Return>", self.finish_name)
            self.name_entry.bind("<FocusOut>", self.finish_name)
            self.name_entry.bind("<Escape>", lambda e: self.finish_name(cancel=True))
            self.editor.bind_wheel(self.name_entry)
        self.name_label.pack_forget()
        self.name_entry.pack(side=tk.LEFT, expand=True, fill=tk.X)
        self.name_entry.delete(0, "end")
        self.name_entry.insert(0, self.custom_name or self.default_name)
        self.name_entry.focus_set()
        self.name_entry.selection_range(0, "end")

    def finish_name(self, event=None, *, cancel=False):
        if self.name_entry is None or not self.name_entry.winfo_manager():
            return
        value = self.name_entry.get().strip()
        self.name_entry.pack_forget()
        if not cancel and value != (self.custom_name or self.default_name):
            self.custom_name = value
            self.editor.changed()
        self.name_label.config(text=self.custom_name or self.default_name, bg=style.SURFACE, fg=style.TEXT)
        self.name_label.pack(side=tk.LEFT, expand=True, fill=tk.X)
        if event and event.type == tk.EventType.KeyPress:
            self.entry.focus_set()
        return "break"

    def _neighbor(self, column, step):
        px = self.theme.px
        box = tk.Frame(self.frame, bg=style.NAV, width=1, height=1)
        box.grid(row=0, column=column, sticky="nsew", padx=(1, 0))
        box.pack_propagate(False)
        self.neighbors[step] = box
        tk.Label(box, padx=px(9), fg="#8b9cad", bg=style.NAV, font=("Consolas", -px(14)), width=1)
        tk.Label(box, font=self.theme.small, anchor="w", padx=px(9), fg="#8193a6", bg=style.NAV, width=1)

        def shade(active):
            if self.editor.number + step < 1:
                return
            for w in (box, *box.winfo_children()):
                w.configure(bg=style.HOVER if active else style.NAV)

        def click(event):
            number = self.editor.number + step
            if number > len(self.editor.book.bars):
                self.editor.insert(self.part)
            elif number > 0:
                self.editor.show(number, self.part, focus=True)

        for widget in (box, *box.winfo_children()):
            widget.bind("<Enter>", lambda e: shade(True))
            widget.bind("<Leave>", lambda e: shade(False))
            widget.bind("<Button-1>", click)
        self._neighbor_text(step)

    def _neighbor_text(self, step):
        number = self.editor.number + step
        box = self.neighbors[step]
        notes, words = box.winfo_children()
        for widget in (box, notes, words):
            widget.config(bg=style.NAV, cursor="hand2" if number > 0 else "")
        if number < 1:
            words.pack_forget()
            notes.pack_forget()
            return
        blank = number > len(self.editor.book.bars)
        cell = None
        if not blank:
            try:
                cell = self.editor.book.cell(number, self.part)
            except (ValueError, IndexError):
                pass
        text = "＋" if blank else cell.melody if cell else "—"
        notes.config(text=text, anchor="center" if blank else "w")
        notes.pack(fill=tk.X, pady=(self.theme.px(8), 0), expand=blank)
        if cell and any(cell.words):
            words.config(text="  ".join(cell.words))
            words.pack(fill=tk.X, pady=self.theme.px(5))
        else:
            words.pack_forget()

    def reload(self, cell, instrument):
        """Moving one measure should not rebuild the entire grid of native widgets."""
        self.loading = True
        try:
            self.finish_name(cancel=True)
            previous, previous_instrument = self.original, self.instrument
            self.original, self.instrument = cell, instrument
            self.custom_name = self.editor.book.names.get(self.part, "")
            self.name_label.configure(text=self.custom_name or self.default_name)
            self.update_eye()
            self._neighbor_text(-1)
            self._neighbor_text(1)
            if self.changed or previous != cell or previous_instrument != instrument:
                self.melody.set(cell.melody)
                self.entry.selection_clear()
                self.entry.xview_moveto(0)
                self.voices = list(dict.fromkeys(("", "sv:teto", "sv:gumi", "teto", cell.voice)))
                sounds = [_(INSTRUMENT_DISPLAY_NAMES.get(instrument, instrument))]
                sounds.extend(_voice_name(v) for v in self.voices[1:])
                self.singer.configure(values=sounds)
                self.singer.current(self.voices.index(cell.voice))
                self.words = list(cell.words)
                self.tones = cell.tones
                self.show_lyrics = bool(cell.voice or any(cell.words))
                self._meter(cell)
                self._slots(cell.pitches)
                if self.strip is not None:
                    self.strip.xview_moveto(0)
            self.changed = False
        finally:
            self.loading = False

    def _build_cell(self):
        px = self.theme.px
        center = tk.Frame(self.frame, bg=style.SURFACE, padx=px(9), pady=px(6))
        center.grid(row=0, column=2, sticky="nsew", padx=(1, 0))
        center.columnconfigure(0, weight=1)
        self.melody = tk.StringVar(center, value=self.original.melody if self.original else "")
        self.entry = ttk.Entry(center, textvariable=self.melody, width=1, font=("Consolas", -px(17)))
        self.entry.grid(row=0, column=0, sticky="ew")
        self.entry.bind("<FocusIn>", self.focus)
        self.entry.bind("<Return>", self.editor.enter)
        self.beats = tk.Label(center, bg=style.SURFACE, fg=style.MINT, font=self.theme.small, width=5)
        self.beats.grid(row=0, column=1, padx=(px(4), 0))
        self.expand = ttk.Button(center, text=_("配词"), cursor="hand2", style="Quiet.TButton",
                                 width=0, command=self._align)
        self.expand.grid(row=0, column=2)
        self.strip = None
        if not self.original:
            self.entry.config(state="disabled")
            self.expand.grid_remove()
            return
        self._meter(self.original)
        self._slots(self.original.pitches)
        self.melody.trace_add("write", self._melody_changed)

    def _voice_changed(self, event):
        self.focus()
        if self.singer.current():
            self.show_lyrics = True
            self._display_strip()
        self._changed()

    def _scroll(self, first, last):
        self.scroll.set(first, last)
        if (float(first) > 0 or float(last) < 1) and self.strip.winfo_manager():
            self.scroll.grid(row=2, column=0, columnspan=3, sticky="ew")
        else:
            self.scroll.grid_remove()

    def _align(self):
        self.focus()
        self.editor.align(self.part)

    def _display_strip(self):
        self.expand.configure(text=_("配词") + (f" ×{self.tones}" if self.tones > 1 else ""))
        if self.show_lyrics and self.pitches and self.tones == 1:
            if self.strip is None:
                # Instrument rows and rests need no per-syllable windows.
                center = self.entry.master
                self.strip = tk.Canvas(center, bg=style.SURFACE, height=self.theme.px(49), width=1,
                                       highlightthickness=0)
                self.scroll = style.Scrollbar(center, orient=tk.HORIZONTAL, command=self.strip.xview)
                self.strip.configure(xscrollcommand=self._scroll)
                self.row = tk.Frame(self.strip, bg=style.SURFACE)
                self.strip.create_window(0, 0, window=self.row, anchor=tk.NW)
                self.row.bind("<Configure>", lambda e: self.strip.configure(scrollregion=self.strip.bbox("all")))
                self.editor.bind_wheel(self.strip)
                self.editor.bind_wheel(self.scroll)
            if not self.inputs:
                self._make_fields()
            self.strip.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(self.theme.px(3), 0))
        elif self.strip is not None:
            self.strip.grid_remove()
            self.scroll.grid_remove()

    def _slots(self, pitches):
        self.inputs, self.fields, self.pitches = [], [], pitches
        if len(self.words) < len(pitches):
            self.words.extend([""] * (len(pitches) - len(self.words)))
        self._display_strip()

    def _make_fields(self):
        px = self.theme.px
        # Reuse entries across pages. Creating hundreds of native windows per click
        # is costly on high-DPI displays, especially on dense vocal passages.
        loading, self.loading = self.loading, True
        try:
            for i, pitch in enumerate(self.pitches):
                if i == len(self.pool):
                    col = tk.Frame(self.row, bg=style.SURFACE)
                    label = tk.Label(col, font=self.theme.small, bg=style.SURFACE, fg=style.LILAC)
                    label.pack()
                    var = tk.StringVar(col)
                    field = ttk.Entry(col, width=5, font=self.theme.ui, justify="center", textvariable=var)
                    field.pack(fill=tk.X)
                    field.bind("<FocusIn>", lambda e, widget=col: self.focus(e, widget))
                    field.bind("<<Paste>>", lambda e, n=i: self._paste(n))
                    field.bind("<Return>", self.editor.enter)
                    var.trace_add("write", self._changed)
                    self.editor.bind_wheel(col)
                    self.pool.append((col, label, var, field))
                col, label, var, field = self.pool[i]
                if not col.winfo_manager():
                    col.pack(side=tk.LEFT, padx=(0, px(5)))
                label.config(text=pitch)
                var.set(self.words[i])
                self.inputs.append(var)
                self.fields.append(field)
            for col, *_rest in self.pool[len(self.pitches):]:
                col.pack_forget()
        finally:
            self.loading = loading

    def focus(self, event=None, column=None):
        self.editor.focus_part(self.part)
        if column:
            left, width = self.strip.canvasx(0), self.strip.winfo_width()
            x = column.winfo_x()
            if x < left or x + column.winfo_width() > left + width:
                self.strip.xview_moveto(max(0, x - width // 4) / max(1, self.row.winfo_width()))

    def _paste(self, start):
        try:
            text = self.frame.clipboard_get().strip().replace("／", "/")
        except tk.TclError:
            return
        if "/" not in text:
            return
        words = text.split("/")
        if start + len(words) > len(self.inputs):
            self.editor.message(_("音节比剩余格数多，请检查分词。"), True)
            return "break"
        for index, word in enumerate(words, start):
            self.inputs[index].set(word.strip())
        self.fields[start + len(words) - 1].focus_set()
        return "break"

    def _meter(self, cell):
        complete = not cell.meter or abs(cell.beats - cell.meter) < 0.001
        beats = f"{cell.beats:g}" + (f"/{cell.meter}" if cell.meter else "")
        self.beats.config(text=beats, fg=style.MINT if complete else style.GOLD)
        return complete

    def _read(self):
        words = (field.get().strip() for field in self.inputs)
        self.words[:len(self.inputs)] = ["" if word == "_" else word for word in words]

    def _changed(self, *args):
        if self.loading:
            return
        self.changed = True
        self.editor.changed()

    def _melody_changed(self, *args):
        if self.loading:
            return
        self._changed()
        self.cancel()
        self.timer = self.frame.after(130, self.check)

    def cancel(self):
        if self.timer:
            self.frame.after_cancel(self.timer)
        self.timer = None

    def check(self):
        self.cancel()
        self._read()
        try:
            cell = self.editor.book.cell(self.editor.number, self.part, self.melody.get().strip())
        except (ValueError, ParseError) as error:
            self.editor.message(f"P{self.part}  {error}", True)
            return None
        if cell.pitches != self.pitches or cell.tones != self.tones:
            self.tones = cell.tones
            self._slots(cell.pitches)
        if not self._meter(cell):
            self.editor.message(_("拍数与拍号不符。可继续输入或手动写入。"), True)
        if any(self.words[len(self.pitches):]):
            self.editor.message(_("音符减少，手动写入将移除末尾多出的歌词。"), True)
        return cell


class MeasureEditor(tk.Frame):
    """All current cells are one draft and one text undo step."""

    PREPARE_LIMIT = 12  # Bound speculative work even on a full orchestral score.

    def __init__(self, master, theme, book, *, publish, navigate, align, toggle_visibility, audition):
        super().__init__(master, bg=style.SURFACE)
        self.theme, self.book = theme, book
        self.publish, self.navigate = publish, navigate
        self.align = align
        self.audition = audition
        self.toggle_visibility = toggle_visibility
        self.number, self.part = 1, 0
        self.timer = None
        self.rows = {}
        self._build()
        self.bind("<Destroy>", self._destroy, add="+")

    def _build(self):
        px = self.theme.px
        nav = ttk.Frame(self, padding=(0, px(5), px(10), px(5)))
        nav.pack(fill=tk.X)
        _columns(nav, px)
        self.add_part = ttk.Button(nav, text="＋ " + _("音轨"), style="Live.TButton", width=0,
                                   cursor="hand2", command=self._open_menu)
        self.add_part.grid(row=0, column=0, sticky="ew", padx=px(8))
        self.menu = tk.Menu(self, tearoff=False)
        for kind in ("sv:teto", "sv:gumi", "teto"):
            self.menu.add_command(label=_voice_name(kind), command=lambda v=kind: self._add(v))
        self.menu.add_separator()
        choices = ["grand_piano", "guitar_electric", "guitar", "bass_electric", "drums"]
        for kind in choices + sorted(VALID_INSTRUMENT_TAGS.difference(choices, ["piano"])):
            self.menu.add_command(label=_(INSTRUMENT_DISPLAY_NAMES.get(kind, kind)),
                                  command=lambda v=kind: self._add(v))
        self.prev = ttk.Button(nav, width=1, style="Nav.TButton", cursor="hand2",
                               command=lambda: self.show(self.number - 1, self.part, focus=True))
        self.prev.grid(row=0, column=1, sticky="ew")
        self.next = ttk.Button(nav, width=1, style="Nav.TButton", cursor="hand2", command=self._next)
        self.next.grid(row=0, column=3, sticky="ew")
        current = ttk.Frame(nav)
        current.grid(row=0, column=2, sticky="ew", padx=px(8))
        self.measure = ttk.Spinbox(current, from_=1, width=4, font=self.theme.ui, justify="center",
                                   command=self._go_to_number)
        self.measure.pack(side=tk.LEFT)
        self.measure.bind("<Return>", self._go_to_number)
        self.count = ttk.Label(current, font=self.theme.strong, foreground=style.MINT)
        self.count.pack(side=tk.LEFT, padx=px(5))
        self.add_measure = ttk.Button(current, text=_("插入小节"), width=0, style="Quiet.TButton",
                                      command=self.insert, cursor="hand2")
        self.add_measure.pack(side=tk.RIGHT)
        foot = ttk.Frame(self, padding=(px(10), px(3)))
        foot.pack(side=tk.BOTTOM, fill=tk.X)
        self.apply = ttk.Button(foot, text=_("写入"), width=0, style="Play.TButton", cursor="hand2",
                                command=lambda: self.commit(explicit=True))
        self.apply.pack(side=tk.RIGHT)
        ttk.Button(foot, text=_("还原"), width=0, style="Quiet.TButton", cursor="hand2",
                   command=self._discard).pack(side=tk.RIGHT, padx=px(6))
        self.listen = ttk.Button(foot, text=_("试听合奏"), width=0, style="Live.TButton",
                                 cursor="hand2", command=self.audition)
        self.listen.pack(side=tk.RIGHT)
        self.status = ttk.Label(foot, anchor="w", style="Small.TLabel", width=1)
        self.status.pack(fill=tk.X, side=tk.LEFT, expand=True)
        self.body = tk.Canvas(self, height=1, width=1, highlightthickness=0, bg=style.SURFACE,
                              yscrollincrement=px(1))
        scrollbar = style.Scrollbar(self, orient=tk.VERTICAL, command=self.body.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.body.configure(yscrollcommand=scrollbar.set)
        self.body.pack(fill=tk.BOTH, expand=True)
        self.table = tk.Frame(self.body, bg=style.EDGE)
        self.window_id = self.body.create_window(0, 0, window=self.table, anchor="nw")
        self.body.bind("<Configure>", lambda e: self.body.itemconfigure(self.window_id, width=e.width))
        self.table.bind("<Configure>", lambda e: self.body.configure(scrollregion=self.body.bbox("all")))
        # One binding per event, shared by every entry through Tk's bind tags.
        self._wheel_tag = tk.Frame(self)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self._wheel_tag.bind(sequence, self._wheel)
        self.bind_wheel(self.body)

    def bind_wheel(self, widget):
        # Scope wheel bindings to this pane, including its child entries.
        tag = str(self._wheel_tag)
        tags = widget.bindtags()
        if tag not in tags:
            widget.bindtags((tag, *tags))
        for child in widget.winfo_children():
            self.bind_wheel(child)

    def _wheel(self, event):
        sign = -1 if event.num == 4 or event.delta > 0 else 1
        self.body.yview_scroll(sign * self.theme.px(46), "units")
        return "break"

    def _open_menu(self):
        self.menu.tk_popup(self.add_part.winfo_rootx(), self.add_part.winfo_rooty() + self.add_part.winfo_height())

    def _go_to_number(self, event=None):
        try:
            value = int(self.measure.get())
        except ValueError:
            value = self.number
        self.show(value, self.part)
        return "break"

    def _next(self):
        if self.number < len(self.book.bars):
            self.show(self.number + 1, self.part, focus=True)
        else:
            self.insert()

    def message(self, text, error=False):
        self.status.config(text=text, foreground=style.CORAL if error else style.MUTED)

    def _cancel(self):
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None
        for row in self.rows.values():
            row.cancel()

    def _destroy(self, event):
        if event.widget is self:
            self._cancel()

    def hide(self):
        self._cancel()
        self.place_forget()
        self.book = None

    def _new_row(self, pi, cell, instrument):
        row = self.rows[pi] = PartRow(self, pi, cell, instrument)
        self.bind_wheel(row.frame)
        if pi + 1 in self.rows:
            row.frame.pack_configure(before=self.rows[pi + 1].frame)

    def prepare_row(self, book, number):
        """Prepare just one unmapped row, without moving the cursor or publishing edits."""
        self.number = number
        si, bi = book.bars[number - 1]
        pi = len(self.rows)
        count = min(self.PREPARE_LIMIT, len(book.lines[si]))
        if pi >= count or (si, pi, bi) not in book.ranges:
            return False
        cell = book.cell(number, pi)
        if len(cell.pitches) > 16 and (cell.voice or any(cell.words)):
            return False
        self.book = book
        try:
            self._new_row(pi, cell, book.score.section_part_instruments[si][pi])
        finally:
            self.book = None
        return pi + 1 < count

    def _discard(self):
        self.show(self.number, self.part, discard=True)

    def focus_part(self, part, *, reveal=True):
        if part not in self.rows:
            return
        if self.part in self.rows:
            self.rows[self.part].edge.configure(bg=style.SURFACE)
        self.part = part
        row = self.rows[part]
        row.edge.configure(bg=style.MINT)
        if reveal:
            self.navigate(self.book, self.number, part)
        self.after_idle(self._see_row)

    def _see_row(self):
        if not self.winfo_exists() or self.part not in self.rows:
            return
        row = self.rows[self.part].frame
        top, bottom = row.winfo_y(), row.winfo_y() + row.winfo_height()
        y, h = self.body.canvasy(0), self.body.winfo_height()
        if top < y or bottom > y + h:
            target = top if top < y else max(0, bottom - h)
            self.body.yview_moveto(target / max(1, self.table.winfo_height()))

    def show(self, number=1, part=0, *, discard=False, reveal=True, focus=False):
        if not discard and not self.commit():
            self.measure.set(self.number)
            return False
        self._cancel()
        count = len(self.book.bars)
        self.number = max(1, min(number, count))
        self.measure.config(to=max(1, count))
        self.measure.set(self.number)
        self.count.config(text=f"/ {count}  " + _("小节"))
        self.prev.config(text=f"‹  {self.number-1:02}" if self.number > 1 else "—",
                         state="normal" if self.number > 1 else "disabled")
        last = self.number >= count
        self.next.config(text="＋ " + _("新增小节") if last else f"{self.number+1:02}  ›",
                         style="Live.TButton" if last else "Nav.TButton")
        if last:
            self.add_measure.pack_forget()
        else:
            self.add_measure.pack(side=tk.RIGHT)
        size = len(self.book.lines[self.book.bars[self.number - 1][0]]) if count else 0
        for pi in list(self.rows):
            if pi >= size:
                self.rows.pop(pi).frame.destroy()
        self.apply.configure(state="normal" if count else "disabled")
        self.listen.configure(state="normal" if count else "disabled")
        if not count:
            self.message(_("点击「＋ 音轨」选择歌手或乐器并创建第一小节。"))
            return True
        si, bi = self.book.bars[self.number - 1]
        for pi in range(len(self.book.lines[si])):
            cell = self.book.cell(self.number, pi) if (si, pi, bi) in self.book.ranges else None
            instrument = self.book.score.section_part_instruments[si][pi]
            if pi in self.rows and self.rows[pi].original and cell:
                self.rows[pi].reload(cell, instrument)
            else:
                if pi in self.rows:
                    self.rows.pop(pi).frame.destroy()
                self._new_row(pi, cell, instrument)
        self.message(_("点声部名改名，点眼睛切换预览，点灰色小节跳转。Tab 换格，回车写入。"))
        self.focus_part(min(part, len(self.rows) - 1), reveal=reveal)
        if focus:
            self.rows[self.part].entry.focus_set()
        return True

    def changed(self):
        self.message(_("正在对齐…"))
        if self.timer:
            self.after_cancel(self.timer)
        self.timer = self.after(850, self._auto_commit)

    def _auto_commit(self):
        self.timer = None
        self.commit(automatic=True)

    def enter(self, event):
        self.commit(explicit=True)
        return "break"

    def commit(self, *, automatic=False, explicit=False):
        self._cancel()
        updates, names = {}, {}
        complete = True
        for pi, row in self.rows.items():
            if not automatic:
                row.finish_name()
            if row.custom_name != self.book.names.get(pi, ""):
                names[pi] = row.custom_name
            if not row.changed:
                continue
            cell = row.check()
            if not cell or (not explicit and any(row.words[len(row.pitches):])):
                return False
            if not row._meter(cell):
                if automatic:
                    return False
                complete = False
            row._read()
            updates[pi] = (cell.melody, row.words[:len(row.pitches)], row.voices[row.singer.current()])
        if not updates and not names:
            return True
        try:
            updated = self.book.write_many(self.number, updates, names)
            self.publish(self.book, updated)
        except (ValueError, ParseError) as error:
            self.message(str(error), True)
            return False
        self.book = updated
        for pi in updates:
            row = self.rows[pi]
            del row.words[len(row.pitches):]
            row.original = updated.cell(self.number, pi)
            row.changed = False
        self.navigate(self.book, self.number, self.part)
        self.message(_("已同步到文本") if complete else _("已写入，拍数与拍号不符。"))
        return True

    def insert(self, part=None):
        if not self.book.bars:
            self._add("grand_piano")
        elif self.commit():
            try:
                updated = self.book.insert_bar(self.number)
                self.publish(self.book, updated)
                self.book = updated
                self.show(self.number + 1, self.part if part is None else part, focus=True)
                self.rows[self.part].entry.selection_range(0, "end")
            except (ParseError, ValueError) as error:
                self.message(str(error), True)

    def _add(self, kind):
        if not self.commit():
            return
        try:
            updated = self.book.add_track(kind)
            self.publish(self.book, updated)
            self.book = updated
            self.show(self.number, len(updated.lines[0]) - 1, focus=True)
            self.rows[self.part].entry.selection_range(0, "end")
        except (ParseError, ValueError) as error:
            self.message(str(error), True)

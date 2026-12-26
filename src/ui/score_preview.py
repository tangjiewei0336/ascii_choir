"""Scrollable, clickable music systems. No Tk calls during layout."""
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from src.core.parser import ParsedScore, parse
from src.core.preprocessor import expand_imports
from src.instruments.instrument_dialog import INSTRUMENT_DISPLAY_NAMES
from src.instruments.instrument_registry import can_play_note, midi_to_simplified_notation
from src.ui import studio_theme as studio
from src.ui.measure_editor import _voice_name
from src.utils import drum_notation as drums
from src.utils.bar_editor import track_names
from src.utils.bar_utils import score_ranges, PlayingBar
from src.utils.i18n import _
from src.utils.renderer import PreviewBar, PreviewLayout, PreviewNotation
from src.utils.track_visibility import hidden_tracks, visibility_mapping


@dataclass
class PreviewDocument:
    source: str
    score: ParsedScore
    layout: PreviewLayout
    ranges: dict[tuple[int, int, int], tuple[int, int]]
    hidden: frozenset[int]
    notation: PreviewNotation

    @property
    def part_count(self):
        return max(map(len, self.score.sections), default=0)

    @classmethod
    def build(cls, source: str, base_dir: Path, size: int, width: int, *, previous=None, book=None):
        offsets = [] if r"\import{" in source else None
        prior = previous.notation if previous else None
        # Imported files may have changed on disk without changing the parent.
        translate = visibility_mapping(previous.source, source) if previous and offsets is None else None
        if translate is not None:
            score, notation = previous.score, previous.notation
            ranges = previous.ranges
            if source != previous.source:
                ranges = {k: (translate(a), translate(b - 1) + 1) for k, (a, b) in ranges.items()}
        elif book is not None and book.source == source:
            score, ranges = book.score, book.ranges
            notation = PreviewNotation(score, book.lanes, previous=prior)
        else:
            expanded = expand_imports(source, base_dir, offsets=offsets)
            score = parse(expanded, previous=previous.score if previous else None)
            notation = PreviewNotation(score, previous=prior)
            ranges = score_ranges(score, expanded)
        hidden = hidden_tracks(source)
        layout = notation.layout(size, width, track_names(source), hidden,
                                 previous=previous.layout if previous else None)
        if offsets is not None:
            for key, (a, b) in ranges.items():
                start = offsets[a]
                if source.startswith(r"\import{", start):
                    ranges[key] = start, source.index("}", start) + 1
                else:
                    ranges[key] = start, offsets[b - 1] + 1
        return cls(source, score, layout, ranges, hidden, notation)

    def locate(self, bar: PreviewBar, part: int) -> tuple[int, int] | None:
        # A short track can leave an empty row in the final measures.
        if part not in bar.part_indices:
            return None
        for pi in (part, *bar.part_indices):
            span = self.ranges.get((bar.section, pi, bar.index))
            if span:
                return span
        return None


class DrumLegend(tk.Toplevel):
    """Read the actual kit by note shape, position and MIDI id without changing the score."""

    def __init__(self, parent, theme, keys, audition):
        super().__init__(parent)
        self.withdraw()
        self.title(_("鼓谱图例") + "  ·  ASCII Choir")
        self.transient(parent)
        self.configure(bg=studio.SURFACE)
        px = theme.px
        header = ttk.Frame(self, padding=(px(14), px(10)))
        header.pack(fill=tk.X)
        ttk.Label(header, text=_("鼓谱图例"), font=theme.font(17, "bold")).pack(side=tk.LEFT)
        ttk.Button(header, command=self.destroy, text=_("关闭"), width=6, style="Quiet.TButton",
                   cursor="hand2").pack(side=tk.RIGHT)
        self.midis = drums.ordered(keys or drums.KIT)
        self.images = []
        columns = 2 if len(self.midis) > 5 and self.winfo_screenwidth() > px(590) else 1
        space = px(5)
        row = space * 12
        width = px(264)
        height = row * ((len(self.midis) + columns - 1)//columns)
        view = min(height, int(self.winfo_screenheight()*.68))
        hint = _("点击鼓件试听")
        caption = ttk.Label(self, text=hint, style="Small.TLabel", padding=(px(14), px(6)))
        caption.pack(side=tk.BOTTOM, fill=tk.X)
        canvas = self.canvas = tk.Canvas(
            self, width=width*columns, height=view, bg=studio.SURFACE, highlightthickness=0,
            scrollregion=(0, 0, width*columns, height), yscrollincrement=px(15))
        if view < height:
            scrollbar = studio.Scrollbar(self, orient=tk.VERTICAL, command=canvas.yview)
            canvas.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                canvas.bind(event, lambda e: canvas.yview_scroll(-3 if e.num == 4 or e.delta > 0 else 3, "units"))
        canvas.pack(fill=tk.BOTH, expand=True)
        for i, midi in enumerate(self.midis):
            x, y = (i % columns)*width, (i//columns)*row + row//2
            image = ImageTk.PhotoImage(drums.legend_symbol(midi, space, paper=False), master=self)
            self.images.append(image)
            canvas.create_image(x+px(28), y, image=image)
            canvas.create_text(x+px(55), y-px(10), anchor="w", text=drums.label(midi),
                               fill=studio.TEXT, font=theme.ui)
            canvas.create_text(x+px(55), y+px(11), anchor="w", text=midi_to_simplified_notation(midi),
                               fill=studio.MINT, font=("Consolas", -px(15), "bold"))
            canvas.create_text(x+width-px(14), y+px(11), anchor="e", text=f"MIDI {midi}",
                               fill=studio.MUTED, font=theme.small)
            canvas.create_line(x+px(12), y+row//2, x+width-px(12), y+row//2, fill=studio.EDGE)

        ring = canvas.create_rectangle(0, 0, 0, 0, outline=studio.MINT, state="hidden")

        def target(event):
            i = int(canvas.canvasy(event.y)//row) * columns + event.x//width
            if 0 <= i < len(self.midis):
                x, y = (i % columns)*width, (i//columns)*row
                canvas.config(cursor="hand2")
                canvas.coords(ring, x+1, y+1, x+width-2, y+row-2)
                canvas.itemconfigure(ring, state="normal")
                return self.midis[i]
            leave()

        def leave(event=None):
            canvas.config(cursor="")
            canvas.itemconfigure(ring, state="hidden")

        def listen(event):
            midi = target(event)
            if midi is None:
                return
            if not can_play_note("drums", midi):
                caption.configure(text=_("没有对应的鼓采样。"))
            elif audition(midi_to_simplified_notation(midi)):
                caption.configure(text=hint + "  ·  " + drums.label(midi))
            else:
                caption.configure(text=_("请先停止播放或导出。"))

        canvas.bind("<Motion>", target)
        canvas.bind("<Leave>", leave)
        canvas.bind("<Button-1>", listen)
        self.bind("<Escape>", lambda e: self.destroy())
        self.resizable(False, False)
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width()-w)//2
        y = parent.winfo_rooty() + (parent.winfo_height()-h)//2
        self.geometry(f"+{max(0, min(x, self.winfo_screenwidth()-w))}+{max(0, min(y, self.winfo_screenheight()-h-px(52)))}")
        self.deiconify()
        studio._title_bar(self)

    def destroy(self):
        self.images.clear()
        super().destroy()


class TrackMenu(tk.Menu):
    """One check mark per original part, including parts absent in the current section."""

    def __init__(self, master, apply, toggle, legend=None):
        super().__init__(master, tearoff=False)
        self.apply, self.toggle = apply, toggle
        self.legend = legend
        self.flags = {}

    def fill(self, score, source):
        self.delete(0, tk.END)
        self.flags.clear()
        names = track_names(source)
        hidden = hidden_tracks(source)
        count = max(map(len, score.sections), default=0)
        singers = {pi: _voice_name(str(voice)) for section in score.section_lyrics
                   for pi, _, voice, _, _volume in section if voice is not None}
        self.add_command(label=_("显示全部音轨"), command=lambda: self.apply(set()))
        if singers and set(range(count)) - singers.keys():
            self.add_command(label=_("只看人声"), command=lambda: self.apply(set(range(count)) - singers.keys()))
        self.add_separator()
        for pi in range(count):
            instrument = next((part[pi] for part in score.section_part_instruments if pi in part), "")
            sound = singers.get(pi) or _(INSTRUMENT_DISPLAY_NAMES.get(instrument, instrument))
            label = "  ·  ".join(dict.fromkeys(s for s in (names.get(pi), sound) if s))
            flag = self.flags[pi] = tk.BooleanVar(self, value=pi not in hidden)
            self.add_checkbutton(label=f"P{pi}   {label}", variable=flag,
                                 command=lambda part=pi: self.toggle(part))
        if self.legend and any(drums.parts(score)):
            self.add_separator()
            self.add_command(label=_("鼓谱图例") + "…", command=self.legend)


class ScorePreview:
    """Keep only tiles intersecting the viewport, plus a small scroll margin."""
    TILE_WIDTH = 1280
    TILE_HEIGHT = 512

    def __init__(self, canvas: tk.Canvas, xscroll, yscroll, *, on_click, counter, follow, px,
                 on_legend=None):
        self.canvas = canvas
        self.on_click = on_click
        self.on_legend = on_legend
        self.counter = counter
        self.follow = follow
        self.px = px
        self.document: PreviewDocument | None = None
        self.tiles = {}
        self.pins = {}
        self.by_source = {}
        self.by_measure = {}
        self.focus_part = 0
        self.selected = None
        self.current = None
        self._timer = None
        self._drag = None
        self._cursor = ""
        canvas.configure(
            xscrollincrement=1, yscrollincrement=1,
            xscrollcommand=lambda a, b: self._scrolled(xscroll, a, b),
            yscrollcommand=lambda a, b: self._scrolled(yscroll, a, b),
        )
        xscroll.configure(command=self._xview)
        canvas.bind("<Button-1>", self._click)
        canvas.bind("<Motion>", self._hover)
        for button in (2, 3):
            canvas.bind(f"<ButtonPress-{button}>", self._start_drag)
            canvas.bind(f"<B{button}-Motion>", self._pan)
            canvas.bind(f"<ButtonRelease-{button}>", self._end_drag)
        for key, amount in (("Left", -1), ("Right", 1), ("Up", -1), ("Down", 1)):
            canvas.bind(f"<{key}>", lambda e, a=amount, v=key in ("Up", "Down"): self.scroll(a, v))
        canvas.bind("<Home>", lambda e: self._xview("moveto", 0))
        canvas.bind("<End>", lambda e: self._xview("moveto", 1))

    def _xview(self, *args):
        if self.current:
            self.follow.set(False)
        self.canvas.xview(*args)
        return "break"

    def scroll(self, steps, vertical=False):
        if vertical:
            self.canvas.yview_scroll(round(steps * self.px(44)), "units")
        else:
            self._xview("scroll", round(steps * self.px(88)), "units")
        return "break"

    def _start_drag(self, event):
        self._drag = (event.x, event.y)
        self.canvas.scan_mark(event.x, event.y)
        self._cursor = "fleur"
        self.canvas.configure(cursor=self._cursor)

    def _pan(self, event):
        if self._drag:
            if self.current and abs(event.x - self._drag[0]) > self.px(3):
                self.follow.set(False)
            self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _end_drag(self, event):
        self._drag = None
        self._hover(event)

    def _scrolled(self, scrollbar, first, last):
        scrollbar.set(first, last)
        if self.document and self._timer is None:
            self._timer = self.canvas.after_idle(self.paint)

    def reset(self, *, keep_tiles=False):
        if self._timer is not None:
            self.canvas.after_cancel(self._timer)
            self._timer = None
        self.document = None
        if keep_tiles:
            self.canvas.delete("playing", "chosen")
        else:
            self.canvas.delete("all")
            self.canvas.configure(scrollregion=(0, 0, 1, 1), cursor="")
            self._cursor = ""
            self.tiles.clear()
            self.pins.clear()
        self._drag = None
        self.by_source.clear()
        self.by_measure.clear()
        self.selected = self.current = None
        self.focus_part = 0
        self.counter.set("")

    def show(self, document: PreviewDocument):
        x, y = self.canvas.canvasx(0), self.canvas.canvasy(0)
        anchor = None
        if self.document:
            old = self.document.layout
            anchor = old.at_x(x + old.frozen_width)
        selected, part = self.selected, self.focus_part
        layout = document.layout
        reuse = bool(self.document and layout.row_style and layout.row_style == old.row_style)
        if reuse:
            for a, b in list(self.tiles):
                if not layout.unchanged(old, a, self.TILE_WIDTH):
                    self.canvas.delete(self.tiles.pop((a, b))[0])
                    pin = self.pins.pop(("bar", a), None)
                    if pin:
                        self.canvas.delete(pin[0])
        self.reset(keep_tiles=reuse)
        self.document = document
        self.focus_part = part
        for bar in layout.bars:
            self.by_measure[bar.section, bar.index] = bar
        # An excerpt's time source may be the first (hidden) part.
        for (section, _, index), span in document.ranges.items():
            bar = self.by_measure.get((section, index))
            if bar:
                self.by_source.setdefault(span[0], bar)
        self.canvas.configure(scrollregion=(0, 0, layout.width, layout.height))
        left = top = 0
        if anchor and layout.bars:
            new = layout.bars[min(anchor.number, len(layout.bars)) - 1]
            frac = (x + old.frozen_width - anchor.left) / max(1, anchor.right - anchor.left)
            left = new.left + (new.right - new.left) * frac - layout.frozen_width
            if y > 0 and new.part_indices and anchor.part_indices:
                old_part = anchor.part_at(y + old.frozen_height)
                row = anchor.part_indices.index(old_part)
                nearest = min(new.part_indices, key=lambda pi: abs(pi - old_part))
                new_row = new.part_indices.index(nearest)
                dy = (y + old.frozen_height - anchor.staff_tops[row])
                stride = (*anchor.staff_tops, anchor.bottom)[row + 1] - anchor.staff_tops[row]
                new_stride = (*new.staff_tops, new.bottom)[new_row + 1] - new.staff_tops[new_row]
                top = new.staff_tops[new_row] + dy * new_stride / stride - layout.frozen_height
        self.canvas.yview_moveto(max(0, top) / layout.height)
        self.canvas.xview_moveto(max(0, left) / layout.width)
        if selected and selected.number <= len(layout.bars):
            self.select(layout.bars[selected.number - 1], part)
        elif layout.bars:
            self.counter.set(f"{len(layout.bars)}")
        self.paint()

    def paint(self):
        if self._timer is not None:
            self.canvas.after_cancel(self._timer)
        self._timer = None
        if not self.document:
            return
        layout = self.document.layout
        c = self.canvas
        x, y = max(0, int(c.canvasx(0))), max(0, int(c.canvasy(0)))
        tw, th = self.TILE_WIDTH, self.TILE_HEIGHT
        xs = range(max(0, x - 96) // tw * tw, min(layout.width, x + c.winfo_width() + 160), tw)
        ys = range(max(0, y - 48) // th * th, min(layout.height, y + c.winfo_height() + 64), th)
        visible = {(a, b) for a in xs for b in ys}
        for key in self.tiles.keys() - visible:
            c.delete(self.tiles.pop(key)[0])
        for a, b in visible - self.tiles.keys():
            image = layout.render(a, b, min(tw, layout.width - a), min(th, layout.height - b))
            photo = ImageTk.PhotoImage(image, master=c)
            item = c.create_image(a, b, anchor=tk.NW, image=photo)
            c.tag_lower(item)
            self.tiles[a, b] = item, photo
        # Reuse slices of the same renderer for the frozen part and bar labels.
        fw, fh = layout.frozen_width, layout.frozen_height
        pins = {("part", b): (0, b, fw, min(th, layout.height - b), x, b) for b in ys}
        pins.update({("bar", a): (a, 0, min(tw, layout.width - a), fh, a, y) for a in xs})
        pins["corner", 0] = (0, 0, fw, fh, x, y)
        for key in self.pins.keys() - pins.keys():
            c.delete(self.pins.pop(key)[0])
        for key, (a, b, w, h, left, top) in pins.items():
            if key not in self.pins:
                photo = ImageTk.PhotoImage(layout.render(a, b, w, h), master=c)
                item = c.create_image(left, top, anchor=tk.NW, image=photo, tags="pinned")
                self.pins[key] = item, photo
            item = self.pins[key][0]
            c.coords(item, left, top)
            c.tag_raise(item)

    def _hit(self, event):
        if self.document:
            layout = self.document.layout
            if event.x < layout.frozen_width:
                return None
            x = self.canvas.canvasx(event.x)
            if event.y < layout.frozen_height:
                return layout.hit(x, layout.frozen_height)
            return layout.hit(x, self.canvas.canvasy(event.y))
        return None

    def _drum_label(self, event):
        if not self.document or not self.on_legend:
            return None
        layout = self.document.layout
        if not layout.bars or event.x >= layout.frozen_width or event.y < layout.frozen_height:
            return None
        y = self.canvas.canvasy(event.y)
        if y >= layout.bars[0].bottom:
            return None
        part = layout.bars[0].part_at(y)
        return part if part in self.document.notation.drum_keys else None

    def _hover(self, event):
        cursor = "hand2" if self._hit(event) or self._drum_label(event) is not None else ""
        if self._cursor != cursor and not self._drag:
            self._cursor = cursor
            self.canvas.configure(cursor=cursor)

    def _click(self, event):
        drum = self._drum_label(event)
        if drum is not None:
            self.on_legend(drum)
            return
        bar = self._hit(event)
        if not bar:
            return
        if event.y < self.document.layout.frozen_height:
            part = self.focus_part if self.focus_part in bar.part_indices else bar.part_indices[0]
        else:
            part = bar.part_at(self.canvas.canvasy(event.y))
        span = self.document.locate(bar, part)
        if span and self.on_click(self.document, bar, part, span):
            self.select(bar, part)

    def select(self, bar, part, *, reveal=False):
        self.selected = bar
        self.focus_part = part
        self.canvas.delete("chosen")
        if part in bar.part_indices:
            row = bar.part_indices.index(part)
            bottom = bar.staff_tops[row + 1] if row + 1 < len(bar.staff_tops) else bar.bottom
            self.canvas.create_rectangle(
                bar.left, bar.staff_tops[row], bar.right, bottom,
                outline=studio.LILAC, width=self.px(1.5), tags="chosen",
            )
            self.canvas.tag_raise("pinned")
        if not self.current:
            self._count(bar)
        if reveal:
            self.reveal(bar)

    def _count(self, bar):
        count = len(self.document.layout.bars)
        self.counter.set(f"{bar.number} / {count}" if bar else str(count))

    def reveal(self, bar, x=None):
        c, layout = self.canvas, self.document.layout
        fw, fh = layout.frozen_width, layout.frozen_height
        left, top = c.canvasx(0), c.canvasy(0)
        w = max(self.px(32), c.winfo_width() - fw)
        h = max(self.px(20), c.winfo_height() - fh)
        if x is not None:
            # Chase only the device-reported playhead. No page turns or animation timer.
            target = max(0, x - fw - w * .36)
            target = min(target, max(0, layout.width - c.winfo_width()))
            if abs(target - left) >= 0.5:
                c.xview_moveto(target / layout.width)
            return  # Allow independent vertical scrolling during playback.
        if self.focus_part in bar.part_indices:
            row = bar.part_indices.index(self.focus_part)
            start = bar.staff_tops[row]
            end = (*bar.staff_tops, bar.bottom)[row + 1]
            if start < top + fh or end > top + fh + h:
                target = start - fh - max(0, h - (end - start)) // 3
                c.yview_moveto(max(0, target) / layout.height)
        if bar.left < left + fw or bar.right > left + fw + w:
            target = bar.left - fw - max(0, w - (bar.right - bar.left)) // 3
            c.xview_moveto(max(0, target) / layout.width)

    def track(self, playing: PlayingBar | None, *, excerpt=False, source=None):
        if not self.document:
            return
        if playing and source is not None and source != self.document.source:
            translate = visibility_mapping(source, self.document.source)
            if translate is None:
                playing = None  # A musical edit invalidates the original timeline.
            elif excerpt and playing.position >= 0:
                playing = playing._replace(position=translate(playing.position))
        bar = None
        if playing:
            if excerpt:
                bar = self.by_source.get(playing.position)
            else:
                bar = self.by_measure.get((playing.section, playing.bar))
        if not bar:
            if self.current:
                self.canvas.delete("playing")
                self._count(self.selected)
            self.current = None
            return
        x = bar.playhead(playing.fraction)
        if self.current is not bar:
            self.canvas.delete("playing")
            self.canvas.create_rectangle(
                bar.left, bar.top, bar.right, bar.bottom,
                outline=studio.MINT, width=self.px(2), tags="playing",
            )
            self.canvas.create_line(
                x, bar.top, x, bar.bottom, fill=studio.GOLD, width=self.px(1.5), tags=("playing", "needle"),
            )
            self._count(bar)
            self.canvas.tag_raise("pinned")
            if self.follow.get():
                self.reveal(bar, x)
            self.current = bar
        else:
            self.canvas.coords("needle", x, bar.top, x, bar.bottom)
            if self.follow.get():
                self.reveal(bar, x)

"""
带歌词简谱渲染器：将 ParsedScore 绘制为深色编辑器预览或白底 JPG。
支持上下布局（谱在上、词在下）和左右布局（谱在左、词在右）。
遵循真实乐谱：高音点在上方、低音点在下方；使用全角数字保证对齐。
"""
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path
from typing import Callable, Collection, NamedTuple, Optional

from PIL import Image

from src.core.lyrics import lyric_lanes
from src.utils import drum_notation as drums
from src.core.parser import (
    ParsedScore,
    Part,
    BarContent,
    NoteEvent,
    ChordEvent,
    RestEvent,
    GlissEvent,
    TrillEvent,
    _tonality_to_semitones,
    _PC_TO_DEGREE,
)

# 全角数字 ０１２３４５６７８９，保证 CJK 字体下对齐
_FULLWIDTH = "０１２３４５６７８９"
_BAR_FULLWIDTH = "｜"
# 升降号符号：0=无，1=♯，-1=♭
_ACC_SYMBOLS = {1: "♯", -1: "♭"}


def _midi_to_accidental(midi: int, tonality_offset: int) -> int:
    """根据 MIDI 与调性推算升降号。返回 0=无，1=升，-1=降。简谱惯例：Eb 用 3b，D# 用 2#"""
    base = midi - tonality_offset
    pc = base % 12
    if pc in _PC_TO_DEGREE:
        return 0
    if (pc + 1) % 12 in _PC_TO_DEGREE:
        return -1  # 降号（如 Eb=3b）
    if (pc - 1) % 12 in _PC_TO_DEGREE:
        return 1  # 升号（如 D#=2#）
    return 0


@lru_cache(maxsize=2048)
def _midi_to_display(midi: int, tonality_offset: int) -> tuple[str, int, int, int]:
    """
    将 MIDI 转为简谱显示。
    返回 (全角数字, 下方点数, 上方点数, accidental)。
    真实乐谱：低音点在下、高音点在上。accidental: 0=无，1=♯，-1=♭
    """
    base = midi - tonality_offset
    pc = base % 12
    octave = base // 12 - 5
    acc = _midi_to_accidental(midi, tonality_offset)
    if acc == 1:
        degree = _PC_TO_DEGREE.get((pc - 1) % 12, 1)
    elif acc == -1:
        degree = _PC_TO_DEGREE.get((pc + 1) % 12, 1)
    else:
        degree = _PC_TO_DEGREE.get(pc, 1)
    s = _FULLWIDTH[degree]
    dots_below = max(0, -octave)
    dots_above = max(0, octave)
    return s, dots_below, dots_above, acc


# 显示结构：单音/休止 (degree_str, dots_below, dots_above, accidental)；和弦 list of that
DisplayItem = tuple[str, int, int, int] | list[tuple[str, int, int, int]]


def _duration_to_beam_level(duration_beats: float, base_duration: float) -> int:
    """根据时值计算符尾数：四分=0，八分=1，十六分=2，三十二分=3"""
    if duration_beats <= 0:
        return 0
    ratio = duration_beats / base_duration
    if ratio >= 0.9:
        return 0
    if ratio >= 0.45:
        return 1
    if ratio >= 0.2:
        return 2
    return 3


def _assign_lyrics_to_notes(
    score: ParsedScore,
    lanes=None, previous=None,
) -> tuple[list[list[list[tuple[DisplayItem, Optional[str], Optional[float], bool, bool, list[int], list[int]]]]], list[float]]:
    """
    将 \\lyrics 音节与音符对齐。连音线两个音符都渲染。
    返回: (sections[part_idx][bar_idx][(display_item, lyric, duration_beats, tied_to_next, tied_from_prev, midis, tied_from_prev_midis)], section_base_durations)
    """
    if lanes is None:
        lanes = lyric_lanes(score)
    sections = score.sections
    section_settings = score.section_settings or []

    result: list[list[list[tuple[DisplayItem, Optional[str], Optional[float], bool, bool, list[int], list[int]]]]] = []
    base_durations: list[float] = []
    for sec_idx, sec_parts in enumerate(sections):
        sec_settings = section_settings[sec_idx] if sec_idx < len(section_settings) else score.settings
        base_durations.append(1.0)
        instruments = score.section_part_instruments[sec_idx] if sec_idx < len(score.section_part_instruments) else {}

        sec_result: list[list[list[tuple[DisplayItem, Optional[str], Optional[float], bool, bool, list[int], list[int]]]]] = []
        for part_idx, part in enumerate(sec_parts):
            kit = instruments.get(part_idx) == "drums"
            tonality_offset = 0 if kit else _tonality_to_semitones(sec_settings.tonality)
            if (previous and sec_idx < len(previous.assigned)
                    and part_idx < len(previous.assigned[sec_idx])
                    and kit == (sec_idx < len(previous.drum_parts) and part_idx in previous.drum_parts[sec_idx])
                    and len(part.bars) == len(previous.assigned[sec_idx][part_idx])
                    and all(previous.lanes.get((sec_idx, part_idx, bi)) is lanes[sec_idx, part_idx, bi]
                            for bi in range(len(part.bars)))):
                # The reader shares a lane only when its parsed part (including
                # effective key) and the incoming lyric queues are unchanged.
                sec_result.append(previous.assigned[sec_idx][part_idx])
                continue
            part_result: list[list[tuple[DisplayItem, Optional[str], Optional[float], bool, bool, list[int], list[int]]]] = []
            for bi, bar in enumerate(part.bars):
                words = {}
                for tone, slots in enumerate(lanes[sec_idx, part_idx, bi]):
                    for slot in slots:
                        if slot.text and slot.text != "_":
                            rows = words.setdefault(slot.event, [])
                            rows.extend([""] * (tone - len(rows)))
                            rows.append(slot.text)
                bar_result: list[tuple[DisplayItem, Optional[str], Optional[float], bool, bool, list[int], list[int]]] = []
                for event_index, ev in enumerate(bar.events):
                    lyric = "\n".join(words[event_index]) if event_index in words else None
                    if isinstance(ev, RestEvent):
                        bar_result.append((("０", 0, 0, 0), None, ev.duration_beats, False, False, [], []))
                        continue
                    dur = getattr(ev, "duration_beats", None)
                    tied_to = getattr(ev, "tied_to_next", False)
                    tied_from = getattr(ev, "tied_from_prev", False)
                    if isinstance(ev, NoteEvent):
                        disp = _midi_to_display(ev.midi, tonality_offset)
                        tied_midis = [ev.midi] if tied_from else []
                        bar_result.append((disp, lyric, dur, tied_to, tied_from, [ev.midi], tied_midis))
                    elif isinstance(ev, ChordEvent):
                        parts = [_midi_to_display(m, tonality_offset) for m in ev.midis]
                        tied_midis = getattr(ev, "tied_from_prev_midis", [])
                        bar_result.append((parts, lyric, dur, tied_to, tied_from, ev.midis, tied_midis))
                    elif isinstance(ev, GlissEvent):
                        disp = _midi_to_display(ev.start_midi, tonality_offset)
                        bar_result.append((disp, None, ev.duration_beats, False, False, [ev.start_midi, ev.end_midi], []))
                    elif isinstance(ev, TrillEvent):
                        disp = _midi_to_display(ev.main_midi, tonality_offset)
                        alt = ev.lower_midi if ev.lower_midi is not None else ev.upper_midi
                        bar_result.append((disp, None, ev.duration_beats, False, False, [ev.main_midi, alt], []))
                if kit:
                    # These continuations belong to the printed rhythm only.
                    # Never create another attack in the score or the scheduler.
                    notation = []
                    for disp, words, dur, to, tied, midis, tied_midis in bar_result:
                        pieces = drums.durations(dur)
                        for j, length in enumerate(pieces):
                            notation.append((disp, None if j else words, length,
                                             to or bool(midis and j+1 < len(pieces)),
                                             tied or bool(midis and j), midis, midis if j else tied_midis))
                    bar_result = notation
                part_result.append(bar_result)
            sec_result.append(part_result)
        result.append(sec_result)

    return result, base_durations


# 单张位图的安全上限。编辑器按可见窗口绘制，可浏览超过位图上限的长谱。
_PREVIEW_PIXELS = 12_000_000
_PREVIEW_SIDE = 16_384
_PREVIEW_BG = "#101925"
_INK = "#e4eef8"
_LYRIC = "#63ddd3"
_RULE = "#59728b"
_MUTED = "#849ab4"


@lru_cache(maxsize=24)
def _preview_font(size: int, role: str):
    from PIL import ImageFont

    # Windows 的微软雅黑有假名，但缺少 ♯ 和 ♭。数字、歌词与变音记号独立选字体。
    paths = {
        "digit": ("C:/Windows/Fonts/CascadiaMono.ttf", "C:/Windows/Fonts/consola.ttf",
                  "/System/Library/Fonts/Menlo.ttc", "DejaVuSansMono.ttf"),
        "lyric": ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/meiryo.ttc",
                  "/System/Library/Fonts/PingFang.ttc",
                  "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                  "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        "symbol": ("C:/Windows/Fonts/seguisym.ttf", "C:/Windows/Fonts/meiryo.ttc",
                   "/System/Library/Fonts/Apple Symbols.ttf"),
    }
    for path in (*paths[role], "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=2048)
def _glyph(font, text):
    """Cache monochrome masks for repeated digits, accidentals and syllables."""
    from PIL import ImageDraw
    left, top, right, bottom = font.getbbox(text)
    mask = Image.new("L", (max(1, right - left), max(1, bottom - top)))
    ImageDraw.Draw(mask).text((-left, -top), text, font=font, fill=255)
    return mask


class _Column(NamedTuple):
    tick: float
    pitches: tuple[tuple[str, int, int, int], ...]
    lyrics: tuple[str, ...]
    beams: int
    tied: bool
    dotted: bool = False
    drum_hit: tuple[int, ...] | None = None
    duration: float = 0


class _Measure(NamedTuple):
    number: int
    width: int
    centers: dict[float, int]
    parts: dict[int, list[_Column]]
    beats: float
    drum_parts: frozenset[int] = frozenset()


def _justify(bars: list[_Measure], available: int, cap: int) -> list[_Measure]:
    """Share spare pixels across inter-onset gaps, preserving every part's beat alignment."""
    gaps = sum(len(bar.centers) - 1 for bar in bars)
    spare = min(cap * gaps, available - sum(bar.width for bar in bars))
    if spare <= 0 or not gaps:
        return bars
    result = []
    used = 0
    for bar in bars:
        before = used * spare // gaps
        centers = {tick: x + (used + i) * spare // gaps - before
                   for i, (tick, x) in enumerate(bar.centers.items())}
        used += len(centers) - 1
        result.append(bar._replace(centers=centers, width=bar.width + used * spare // gaps - before))
    return result


def _print_systems(bars: list[_Measure], available: int, cap: int):
    """Keep measures intact. Among equally short layouts, avoid sparse final lines."""
    n = len(bars)
    cost = [(0, 0)] * (n + 1)
    breaks = [n] * n
    for i in range(n - 1, -1, -1):
        width = gaps = 0
        for j in range(i, n):
            width += bars[j].width
            gaps += len(bars[j].centers) - 1
            if width > available and j > i:
                break
            spare = max(0, available - width)
            left = max(0, spare - gaps * cap)
            lines, penalty = cost[j + 1]
            candidate = (lines + 1, penalty + left * left * 8 + spare * spare)
            if j == i or candidate < cost[i]:
                cost[i], breaks[i] = candidate, j + 1
    start = 0
    while start < n:
        end = breaks[start]
        yield _justify(bars[start:end], available, cap)
        start = end


class PreviewBar(NamedTuple):
    number: int
    section: int
    index: int
    left: int
    top: int
    right: int
    bottom: int
    staff_tops: tuple[int, ...]
    part_indices: tuple[int, ...]
    # (relative time, x) pairs include the bar end for the last sustained note.
    beats: tuple[tuple[float, int], ...]

    def part_at(self, y: int) -> int | None:
        if not self.part_indices:
            return None
        return self.part_indices[max(0, bisect_right(self.staff_tops, y) - 1)]

    def playhead(self, fraction: float) -> int:
        t0, x0 = self.beats[0]
        for t, x in self.beats[1:]:
            if fraction <= t:
                return round(x0 + (x - x0) * max(0.0, fraction - t0) / (t - t0))
            t0, x0 = t, x
        return x0


class PreviewLayout(NamedTuple):
    width: int
    height: int
    bars: list[PreviewBar]
    render: Callable[[int, int, int, int], Image.Image]
    frozen_width: int = 0
    frozen_height: int = 0
    measure_cache: dict | None = None
    row_style: tuple | None = None

    def at_x(self, x: float) -> PreviewBar | None:
        """Find a measure on a continuous score without scanning from the start."""
        i = bisect_right(self.bars, x, key=lambda b: b.left) - 1
        return self.bars[i] if i >= 0 and x < self.bars[i].right else None

    def hit(self, x: int, y: int) -> PreviewBar | None:
        if self.frozen_width:
            bar = self.at_x(x)
            return bar if bar and bar.part_indices and bar.top <= y < bar.bottom else None
        return next((b for b in self.bars if b.part_indices and b.top <= y < b.bottom and b.left <= x < b.right), None)

    def unchanged(self, old, left: int, width: int) -> bool:
        """Can a rendered screen tile be kept through this edit?"""
        if (not self.measure_cache or not old.measure_cache or self.row_style != old.row_style
                or min(width, self.width - left) != min(width, old.width - left)):
            return False
        # Include the barline at the left edge. Width changes invalidate all
        # subsequent positions, even if the notes in those measures match.
        i = max(0, bisect_right(self.bars, left - 2, key=lambda b: b.left) - 1)
        while i < len(self.bars) and self.bars[i].left < left + width:
            bar = self.bars[i]
            if (i >= len(old.bars) or old.bars[i].left != bar.left
                    or old.measure_cache[bar.number][1] is not self.measure_cache[bar.number][1]):
                return False
            i += 1
        return True


class PreviewNotation:
    """Assign notes and lyrics once per edit, independently of zoom and track visibility."""
    def __init__(self, score: ParsedScore, lanes=None, *, previous=None):
        self.lanes = lyric_lanes(score, previous=previous.lanes if previous else None) if lanes is None else lanes
        self.assigned, _ = _assign_lyrics_to_notes(score, self.lanes, previous)
        self.settings = score.section_settings or [score.settings]
        self.drum_parts = drums.parts(score)
        self.drum_keys = {}
        for si, section in enumerate(self.drum_parts):
            for pi in section:
                if si < len(self.assigned) and pi < len(self.assigned[si]):
                    self.drum_keys.setdefault(pi, set()).update(
                        m for bar in self.assigned[si][pi] for event in bar for m in event[5])

    def layout(self, size, viewport, part_names=None, hidden_tracks=(), *, previous=None):
        return _layout_preview(self.assigned, max(12, size), viewport, part_names, hidden_tracks,
                               continuous=True, previous=previous, drum_parts=self.drum_parts)

    def paper(self, size: int, width: int, part_names, max_extra: int, hidden_tracks=()) -> PreviewLayout:
        return _layout_preview(self.assigned, size, width, part_names, hidden_tracks,
                               print_spacing=max_extra, settings=self.settings, drum_parts=self.drum_parts)


def layout_score_preview(
    score: ParsedScore, size: int, viewport: int, part_names: dict[int, str] | None = None,
    *, hidden_tracks: Collection[int] = (),
) -> PreviewLayout:
    """Lay out the whole score without allocating a full-score bitmap."""
    return PreviewNotation(score).layout(size, viewport, part_names, hidden_tracks)


def _layout_preview(assigned, size: int, viewport: int | None, part_names=None, hidden_tracks=(),
                    *, continuous=False, print_spacing=None, settings=None, previous=None,
                    drum_parts=()) -> PreviewLayout:
    """The editor has one continuous row per part. Thumbnails and paper wrap at barlines."""
    from PIL import ImageDraw

    @lru_cache(maxsize=64)
    def px(units):
        return max(1, round(size * units / 18))

    number = _preview_font(size, "digit")
    small = _preview_font(px(13), "digit")
    lyric = _preview_font(px(14), "lyric")
    symbol = _preview_font(px(13), "symbol")
    label = _preview_font(px(11), "digit")
    names = {i: (text[:4] + "…" if len(text) > 5 else text)
             for i, text in (part_names or {}).items() if text and i not in hidden_tracks}
    staff_font = _preview_font(px(12), "lyric")
    pad, gutter = px(10), px(28)
    if names:
        gutter += max(staff_font.getbbox(text)[2] for text in names.values()) + px(6)
    drum_rows = {pi for row in drum_parts for pi in row if pi not in hidden_tracks}
    clef_width = px(16) if drum_rows else 0
    gutter += clef_width
    width = min(_PREVIEW_SIDE, viewport or px(1040))
    available = max(px(140), width - gutter - pad * 2)
    paper = print_spacing is not None
    bg, ink, muted, rule, words_color = (
        ("#ffffff", "#111925", "#3d5365", "#83939d", "#123f4a") if paper else
        (_PREVIEW_BG, _INK, _MUTED, _RULE, _LYRIC)
    )

    @lru_cache(maxsize=1024)
    def bounds(font, text):
        return font.getbbox(text)

    def length(font, text):
        left, _, right, _ = bounds(font, text)
        return right - left

    def measure_bar(index, parts, bar_idx, kit):
        # 每一列的宽度要满足当前拍位上最宽的音或歌词，多声部中的休止也参与对齐。
        widths = {}
        rows = {}
        beats = 0.0
        for pi, part in enumerate(parts):
            events = part[bar_idx] if bar_idx < len(part) else ()
            if pi in hidden_tracks:
                # A hidden track can still define the duration or the last bar.
                beats = max(beats, sum(event[2] for event in events))
                continue
            row = []
            rows[pi] = row
            beat = 0.0
            for disp, words, duration, _, tied, midis, _tied_midis in events:
                tick = round(beat, 7)
                pitches = tuple(disp) if isinstance(disp, list) else (disp,)
                lines = tuple(w if len(w) <= 64 else w[:63] + "…" for w in words.split("\n")) if words else ()
                dotted = duration in (1.5, 0.75, 0.375, 0.1875)
                span = px(25 if pi in kit else 32 if dotted or any(p[3] for p in pitches) else 25)
                for word in lines:
                    span = max(span, length(lyric, word) + px(9))
                widths[tick] = max(widths.get(tick, 0), span)
                beams = _duration_to_beam_level(duration / 1.5 if dotted else duration, 1)
                if pi in kit:
                    row.append(_Column(tick, (), lines, 0, tied, False, tuple(midis), duration))
                else:
                    row.append(_Column(tick, pitches, lines, beams, tied, dotted))
                for step in range(1, min(int(duration), _PREVIEW_SIDE // size)):
                    mark = round(beat + step, 7)
                    widths[mark] = max(widths.get(mark, 0), px(25))
                    if pi not in kit:
                        row.append(_Column(mark, (), (), 0, False))
                beat += duration
            beats = max(beat, beats)
        x = px(6)
        centers = {}
        for tick, span in sorted(widths.items()):
            centers[tick] = x + span // 2
            x += span
        if not centers:
            centers[0.0] = px(6)
        return _Measure(index, max(px(38), x + px(6)), centers, rows, beats or 1.0, kit)

    @lru_cache(maxsize=512)
    def pitch_height(pitches):
        # 同一行的单音共用基线。高低音点只增加留白，不挤动数字。
        if len(pitches) == 1:
            _, down, up, _ = pitches[0]
            return px(18) + 2 * px(5) * max(down, up)
        return sum(px(11) + px(2) + px(5) * (down + up) for _, down, up, _ in pitches)

    def staff_metrics(bars, part):
        body, beams, lines = px(18), 0, 0
        for bar in bars:
            if part in bar.drum_parts:
                body = max(body, drums.height(size))
            for col in bar.parts.get(part, ()):
                body = max(body, pitch_height(col.pitches))
                beams = max(beams, col.beams)
                lines = max(lines, len(col.lyrics))
        accents = beams * px(4)
        # Paper starts with the safe minimum. Each page distributes the spare
        # height between its staves and systems after deciding the page breaks.
        return body, accents, body + accents + px(6.5 if paper else 10) + lines * px(19)

    systems = []
    locations = {}
    cache = {} if continuous else None
    previous_bars = previous.measure_cache if previous and previous.measure_cache else {}
    hidden_tracks = frozenset(hidden_tracks)
    index = 1
    pending = []
    for section, parts in enumerate(assigned):
        kit = drum_parts[section] - hidden_tracks if section < len(drum_parts) else frozenset()
        # A changed key, meter or tempo must be marked before its first measure.
        if (paper and pending and settings and 0 < section < len(settings)
                and settings[section] != settings[section - 1]):
            systems.extend(_print_systems(pending, available, print_spacing))
            pending = []
        bars, used = [], 0
        for i in range(max(map(len, parts), default=0)):
            locations[index] = (section, i)
            if continuous:
                # Keep the lookup in the last layout only. A new zoom level or
                # visibility selection always remeasures the affected time grid.
                key = size, hidden_tracks, kit, tuple(part[i] if i < len(part) else None for part in parts)
                old = previous_bars.get(index)
                bar = old[1] if old and old[0] == key else measure_bar(index, parts, i, kit)
                cache[index] = key, bar
            else:
                bar = measure_bar(index, parts, i, kit)
            index += 1
            if continuous or paper:
                if paper and pending and (pending[-1].parts.keys() != bar.parts.keys()
                                          or pending[-1].drum_parts != kit):
                    systems.extend(_print_systems(pending, available, print_spacing))
                    pending = []
                pending.append(bar)
                continue
            if bars and used + bar.width > available:
                systems.append(bars)
                bars, used = [], 0
            bars.append(bar)
            used += bar.width
        if bars:
            systems.append(bars)
    if pending:
        if continuous:
            systems.append(pending)
        else:
            systems.extend(_print_systems(pending, available, print_spacing))

    # 小节号置于上方，声部序号置于左侧。不要为没有歌词的伴奏行预留歌词栏。
    layouts = []
    regions = []
    height, span = pad, 0
    for bars in systems:
        indices = sorted({pi for bar in bars for pi in bar.parts})
        metrics = {pi: staff_metrics(bars, pi) for pi in indices}
        line_height = px(16) + sum(row[2] for row in metrics.values()) + px(7)
        lefts = []
        layouts.append((bars, metrics, height, line_height, lefts))
        y = height + px(16)
        tops = []
        for _, _, stride in metrics.values():
            tops.append(y)
            y += stride
        x = pad + gutter
        for bar in bars:
            lefts.append(x)
            beats = [(tick / bar.beats, x + center) for tick, center in bar.centers.items()]
            beats.append((1.0, x + bar.width))
            regions.append(PreviewBar(
                bar.number, *locations[bar.number], x, height, x + bar.width, y, tuple(tops), tuple(metrics), tuple(beats),
            ))
            x += bar.width
        height += line_height
        span = max(span, sum(bar.width for bar in bars))
    def render(x0: int, y0: int, w: int, h: int, *, row_gap=0) -> Image.Image:
        image = Image.new("RGB", (w, h), bg)
        draw = ImageDraw.Draw(image)

        def center(text, x, y, font, color):
            mask = _glyph(font, text)
            draw.bitmap((x - mask.width // 2, y - mask.height // 2), mask, fill=color)

        def draw_pitches(x, y, pitches):
            if not pitches:
                draw.line((x - px(6), y, x + px(6), y), fill=ink, width=px(1.5))
                return
            digit = number if len(pitches) == 1 else small
            h = px(16 if len(pitches) == 1 else 11)
            cursor = y - pitch_height(pitches) // 2
            for value, down, up, accidental in pitches:
                cy = y if len(pitches) == 1 else cursor + up * px(5) + h // 2
                center(str(int(value)), x, cy, digit, ink)
                if accidental:
                    center(_ACC_SYMBOLS[accidental], x - px(10), cy - px(5), symbol, ink)
                for sign, count in ((-1, up), (1, down)):
                    for k in range(count):
                        dy = cy + sign * (h // 2 + px(2) + k * px(5))
                        radius = px(1.4)
                        draw.ellipse((x - radius, dy - radius, x + radius, dy + radius), fill=ink)
                cursor += h + px(2) + (down + up) * px(5)

        for bars, metrics, top, height, lefts in layouts:
            top -= y0
            if top >= image.height or (row_gap and top > 0):
                break
            if top + height <= 0:
                continue
            first = max(0, bisect_right(lefts, x0 - px(1)) - 1)
            x = lefts[first] - x0
            for j in range(first, len(bars)):
                bar = bars[j]
                # A tile can contain only the frozen track names and clef.
                if x >= image.width + px(1) and j:
                    break
                if x + bar.width + px(1) <= 0:
                    x += bar.width
                    continue
                draw.text((x + px(4), top), f"{bar.number:02}", font=label, fill=muted)
                y = top + px(16)
                for row_index, (i, (body, beams, stride)) in enumerate(metrics.items()):
                    if row_index + 1 < len(metrics):
                        stride += row_gap
                    if y >= image.height:
                        break
                    if y + stride <= 0:
                        y += stride
                        continue
                    cy = y + px(5) + body // 2
                    if bar is bars[0]:
                        kit_label = i in drum_rows and (continuous or i in bar.drum_parts)
                        label_y = cy + drums.staff_offset(size) if kit_label else cy
                        center(f"P{i}", pad + px(9) - x0, label_y, label, muted)
                        if i in names:
                            center(names[i], pad + (gutter - clef_width + px(19)) // 2 - x0, label_y, staff_font, muted)
                        if kit_label:
                            drums.clef(draw, x - clef_width//2, cy, size, paper=paper)
                    if x >= image.width + px(1) or (x >= image.width and i in bar.drum_parts):
                        y += stride
                        continue
                    if i in bar.drum_parts:
                        hits = [drums.Hit(bar.centers[c.tick], c.tick, c.duration, c.drum_hit, c.tied)
                                for c in bar.parts.get(i, ())]
                        drums.paste_bar(image, x, cy, bar.width, size, hits, paper=paper, last=bar is bars[-1])
                        for col in bar.parts.get(i, ()):
                            for line, word in enumerate(col.lyrics):
                                if word:
                                    center(word, x + bar.centers[col.tick],
                                           y + body + beams + px(16) + line * px(19), lyric, words_color)
                        y += stride
                        continue
                    draw.line((x, y + px(2), x, y + stride - px(2)), fill=rule, width=px(1))
                    if bar is bars[-1]:
                        end = x + bar.width
                        draw.line((end, y + px(2), end, y + stride - px(2)), fill=rule, width=px(1))
                    prev, prev_beams = None, 0
                    for col in bar.parts.get(i, ()):
                        cx = x + bar.centers[col.tick]
                        if cx >= image.width + px(1024):
                            break
                        draw_pitches(cx, cy, col.pitches)
                        if col.dotted:
                            radius = px(1.5)
                            dot = cx + px(9)
                            draw.ellipse((dot - radius, cy - radius, dot + radius, cy + radius), fill=ink)
                        if col.tied:
                            left = prev + px(6) if prev is not None else x
                            if left < cx - px(6):
                                draw.arc((left, y, cx - px(6), y + px(12)), 180, 360, fill=ink, width=px(1))
                        for level in range(col.beams):
                            left = prev if prev_beams > level else cx - px(6)
                            by = y + body + px(5) + level * px(4)
                            draw.line((left, by, cx + px(6), by), fill=ink, width=px(1.5))
                        for line, word in enumerate(col.lyrics):
                            if word:
                                center(word, cx, y + body + beams + px(16) + line * px(19), lyric, words_color)
                        prev, prev_beams = cx, col.beams
                    y += stride
                x += bar.width

        return image

    row_style = ((size, tuple(names.items()), frozenset(drum_rows), tuple(layouts[0][1].items()))
                 if continuous and layouts else None)
    return PreviewLayout(gutter + span + pad * 2, height + pad, regions, render,
                         pad + gutter if continuous else 0, pad + px(16) if continuous else 0, cache, row_style)


def _render_preview(assigned, size: int, viewport: int | None, drum_parts=()) -> Image.Image:
    """Single-image callers keep a bounded thumbnail, independent of the scrolling editor."""
    from PIL import ImageDraw

    layout = _layout_preview(assigned, size, viewport, drum_parts=drum_parts)
    width = min(_PREVIEW_SIDE, layout.width)
    limit = min(_PREVIEW_SIDE, _PREVIEW_PIXELS // width)
    if layout.height > limit and size > 12:
        return _render_preview(assigned, max(12, int(size * (limit / layout.height) ** 0.5)), viewport, drum_parts)
    image = layout.render(0, 0, width, min(layout.height, limit))
    if image.height < layout.height or width < layout.width:
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, image.height - size, width, image.height), fill=_PREVIEW_BG)
        draw.text((width // 2, image.height - size), "…", font=_preview_font(size, "digit"), fill=_MUTED)
    return image


def render_to_pil(
    score: ParsedScore,
    layout: str = "vertical",
    font_size: int = 20,
    *,
    preview: bool = False,
    preview_width: int | None = None,
) -> "Image.Image":
    """
    渲染带歌词的简谱为 PIL Image，用于实时预览。
    layout: "vertical" 上下布局（谱在上词在下），"horizontal" 左右布局（谱在左词在右）
    preview=True 使用编辑器深色预览，词在谱下，按 preview_width（像素）将整小节换行。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise ImportError("请安装 Pillow: pip install Pillow")

    assigned, base_durations = _assign_lyrics_to_notes(score)
    if preview:
        return _render_preview(assigned, max(12, font_size), preview_width, drums.parts(score))
    sections = score.sections

    # 优先使用支持中日文的字体
    _font_paths = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msgothic.ttc",
    ]
    font = font_small = font_acc = None
    for fp in _font_paths:
        try:
            if Path(fp).exists():
                font = ImageFont.truetype(fp, font_size)
                font_small = ImageFont.truetype(fp, font_size - 4)
                font_acc = ImageFont.truetype(fp, max(10, font_size // 2))  # 升降号小符号
                break
        except OSError:
            continue
    if font is None:
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
            font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size - 4)
            font_acc = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", max(10, font_size // 2))
        except OSError:
            font = ImageFont.load_default()
            font_small = font_acc = font

    pad = 20
    line_height = font_size + 8
    lyric_height = font_size + 4

    # 和弦用缩小字体：2音 0.85 3音 0.75 4音 0.65
    def _chord_font(n: int):
        scale = [0, 0, 0.85, 0.75, 0.65][min(n, 4)]
        sz = max(10, int(font_size * scale))
        try:
            for fp in _font_paths:
                if Path(fp).exists():
                    return ImageFont.truetype(fp, sz)
        except OSError:
            pass
        return font

    def measure(s: str, f=font) -> tuple[int, int]:
        if "\n" in s:
            sizes = [measure(line, f) for line in s.split("\n")]
            return max(w for w, _ in sizes), len(sizes) * lyric_height
        bbox = f.getbbox(s) if hasattr(f, "getbbox") else f.getsize(s)
        if hasattr(f, "getbbox"):
            return bbox[2] - bbox[0], bbox[3] - bbox[1]
        return bbox[0], bbox[1]

    # 每行：(DisplayItem, lyric, duration_beats, tied_to_next, tied_from_prev, midis, tied_from_prev_midis)
    rows = []
    kits, used = drums.parts(score), set()
    for sec_idx, sec_parts in enumerate(sections):
        for part_idx, part in enumerate(sec_parts):
            if part_idx >= len(assigned[sec_idx]):
                continue
            part_assigned = assigned[sec_idx][part_idx]
            row: list[tuple[DisplayItem | str, Optional[str], Optional[float], bool, bool, list[int], list[int]]] = []
            for bar_idx, bar_data in enumerate(part_assigned):
                row.append(("|", None, None, False, False, [], []))
                for disp, lyric, dur, tied_to, tied_from, midis, tied_midis in bar_data:
                    row.append((disp, lyric, dur, tied_to, tied_from, midis, tied_midis))
            row.append(("|", None, None, False, False, [], []))
            kit = sec_idx < len(kits) and part_idx in kits[sec_idx]
            rows.append((row, sec_idx, kit))
            if kit:
                used.update(m for item in row for m in item[5])
            if part_idx < len(sec_parts) - 1:
                rows.append(([], sec_idx, False))

    if not rows:
        rows = [([((n, 0, 0, 0), None, None, False, False, [], []) for n in "１２３４"], 0, False)]

    gap = 10
    SECTION_GAP = 36  # 乐章之间的垂直间距
    beam_spacing = 4  # 符尾横线间距
    beam_line_height = 2  # 每层符尾高度
    dot_r = 2
    dot_offset = 4
    draw_offset_y = -5  # 字体偏上修正

    def _draw_single_note(draw, x: int, y: int, s: str, dots_below: int, dots_above: int, font, r=dot_r, off=dot_offset, text_offset_y: int = 0, accidental: int = 0, font_acc=None) -> tuple[int, int]:
        """绘制单个音符（含高低音点、升降号）。升降号以小符号绘于数字左上角，不改变数字位置"""
        acc_sym = _ACC_SYMBOLS.get(accidental, "")
        if acc_sym and font_acc:
            acc_bbox = font_acc.getbbox(acc_sym) if hasattr(font_acc, "getbbox") else (0, 0, font_acc.getsize(acc_sym)[0], font_acc.getsize(acc_sym)[1])
            acc_h = (acc_bbox[3] - acc_bbox[1]) if hasattr(font_acc, "getbbox") else font_acc.getsize(acc_sym)[1]
            draw.text((x, y - acc_h - 1), acc_sym, fill=(0, 0, 0), font=font_acc)
        bbox = font.getbbox(s) if hasattr(font, "getbbox") else (0, 0, font.getsize(s)[0], font.getsize(s)[1])
        if hasattr(font, "getbbox"):
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        else:
            w, h = bbox[0], bbox[1]
        draw.text((x, y + text_offset_y), s, fill=(0, 0, 0), font=font)
        num_center_x = x + w // 2
        num_top = y
        num_bottom = y + h
        for _ in range(dots_above):
            draw.ellipse(
                (num_center_x - r, num_top - off - r * 2,
                 num_center_x + r, num_top - off),
                fill=(0, 0, 0),
            )
            num_top -= off + r * 2
        for _ in range(dots_below):
            draw.ellipse(
                (num_center_x - r, num_bottom + off,
                 num_center_x + r, num_bottom + off + r * 2),
                fill=(0, 0, 0),
            )
            num_bottom += off + r * 2
        return w, h

    sustain_line_width = measure("１")[0]  # 增时线每拍宽度

    def _measure_item(item: DisplayItem | str, dur: Optional[float] = None, base_dur: float = 1.0) -> int:
        if item == "|":
            return measure(_BAR_FULLWIDTH)[0]
        if isinstance(item, list):
            n = min(len(item), 4)
            cf = _chord_font(n)
            def _w(s):
                b = cf.getbbox(s) if hasattr(cf, "getbbox") else None
                return b[2] - b[0] if b else cf.getsize(s)[0]
            w = max(_w(s) for s, _, _, _ in item[:4]) if item else measure("１")[0]
        else:
            w = measure(item[0])[0]
        # 增时线：每多一拍加一条横线宽度
        if dur is not None and base_dur > 0 and dur > base_dur:
            extra = max(0, int((dur / base_dur) - 1))
            w += extra * sustain_line_width
        return w

    def _get_note_positions(disp: DisplayItem | str, x: int, y: int, ch: int) -> tuple[list[int], int]:
        """返回 (各音符的 y 坐标列表, 宽度)。用于连音弧线定位，顺序与和弦音符一致"""
        ch = ch or line_height
        row_center = y + ch // 2
        items = [disp] if isinstance(disp, tuple) else disp
        if not isinstance(disp, list) or len(items) <= 1:
            w = measure(items[0][0])[0] if isinstance(disp, tuple) else measure(disp[0][0])[0]
            return [row_center], w
        n = min(len(items), 4)
        cf = _chord_font(n)
        scale = [0, 0, 0.85, 0.75, 0.65][n]
        single_h = (cf.getbbox("１")[3] - cf.getbbox("１")[1]) if hasattr(cf, "getbbox") else int(font_size * scale) + 4
        step_scale = [0, 0, 1.0, 0.95, 0.85][n]
        step = max(6, int(single_h * step_scale))
        total_h = step * (n - 1) + single_h
        start_y = row_center - total_h // 2
        def _cw(s):
            b = cf.getbbox(s) if hasattr(cf, "getbbox") else None
            return b[2] - b[0] if b else cf.getsize(s)[0]
        single_w = max(_cw(s) for s, _, _, _ in items[:4])
        ys = [start_y + i * step + single_h // 2 for i in range(n)]
        return ys, single_w

    def _chord_height(item: DisplayItem | str) -> int:
        """和弦占用高度（堆叠时，字体已压缩）"""
        if not isinstance(item, list) or len(item) <= 1:
            return line_height
        n = min(len(item), 4)
        cf = _chord_font(n)
        single_h = (cf.getbbox("１")[3] - cf.getbbox("１")[1]) if hasattr(cf, "getbbox") else font_size + 4
        step_scale = [0, 0, 1.0, 0.95, 0.85][n]
        step = max(6, int(single_h * step_scale))
        return step * (n - 1) + single_h

    def _draw_note(draw, x: int, y: int, item: DisplayItem | str, font, font_small, content_h: int = 0, num_offset_y: int = 0) -> int:
        """num_offset_y: 仅对音符数字应用的垂直偏移（修正字体偏上）"""
        ch = content_h or line_height
        if item == "|":
            bw, bh = measure(_BAR_FULLWIDTH)[0], measure(_BAR_FULLWIDTH)[1]
            draw_y = y + ch // 2 - bh // 2
            draw.text((x, draw_y), _BAR_FULLWIDTH, fill=(0, 0, 0), font=font)
            return bw
        items: list[tuple[str, int, int]] = [item] if isinstance(item, tuple) else item
        row_center = y + ch // 2
        if len(items) <= 1:
            s, db, da, acc = items[0][0], items[0][1], items[0][2], items[0][3] if len(items[0]) > 3 else 0
            w = measure(s)[0]
            h = (font.getbbox(s)[3] - font.getbbox(s)[1]) if hasattr(font, "getbbox") else font_size + 4
            base_y = row_center - h // 2
            _draw_single_note(draw, x, base_y, s, db, da, font, text_offset_y=num_offset_y, accidental=acc, font_acc=font_acc)
            return w
        # 和弦：上下堆叠，最多 4 个，字体与点按比例缩小
        notes = items[:4]
        n = len(notes)
        cf = _chord_font(n)
        scale = [0, 0, 0.85, 0.75, 0.65][n]
        cr = max(1, int(dot_r * scale))
        coff = max(2, int(dot_offset * scale))
        def _cw(s):
            b = cf.getbbox(s) if hasattr(cf, "getbbox") else None
            return b[2] - b[0] if b else cf.getsize(s)[0]
        single_w = max(_cw(s) for s, _, _, _ in notes)
        single_h = (cf.getbbox("１")[3] - cf.getbbox("１")[1]) if hasattr(cf, "getbbox") else int(font_size * scale) + 4
        step_scale = [0, 0, 1.0, 0.95, 0.85][n]
        step = max(6, int(single_h * step_scale))
        total_h = step * (n - 1) + single_h
        start_y = row_center - total_h // 2
        for i, note_item in enumerate(notes):
            s, dots_below, dots_above = note_item[0], note_item[1], note_item[2]
            acc = note_item[3] if len(note_item) > 3 else 0
            ny = start_y + i * step
            cx = x + (single_w - _cw(s)) // 2
            _draw_single_note(draw, cx, ny, s, dots_below, dots_above, cf, r=cr, off=coff, text_offset_y=num_offset_y, accidental=acc, font_acc=font_acc)
        return single_w

    def row_width(row_items: list, sec_idx: int) -> int:
        base_dur = base_durations[sec_idx] if sec_idx < len(base_durations) else 1.0
        return sum(_measure_item(d, dur, base_dur) + gap for d, _, dur, _, _, _, _ in row_items)

    def _column_width(disp, dur, base_dur, lyric):
        width = _measure_item(disp, dur, base_dur)
        if layout == "vertical" and lyric:
            width = max(width, measure(lyric, font_small)[0])
        return width

    def _bar_widths_in_row(row_items: list, sec_idx: int) -> list[int]:
        """按小节拆分，返回每小节内容宽度（不含小节线）"""
        base_dur = base_durations[sec_idx] if sec_idx < len(base_durations) else 1.0
        widths: list[int] = []
        current = 0
        for d, lyric, dur, _, _, _, _ in row_items:
            if d == "|":
                if current > 0:
                    widths.append(current)
                current = 0
            else:
                if current > 0:
                    current += gap
                current += _column_width(d, dur, base_dur, lyric)
        if current > 0:
            widths.append(current)
        return widths

    # 每乐章内小节号对齐：按小节取各声部最大宽度
    section_bar_widths: dict[int, list[int]] = {}
    for row_items, sec_idx, _kit in rows:
        if not row_items:
            continue
        bw = _bar_widths_in_row(row_items, sec_idx)
        if sec_idx not in section_bar_widths:
            section_bar_widths[sec_idx] = [0] * len(bw)
        for j, w in enumerate(bw):
            if j < len(section_bar_widths[sec_idx]):
                section_bar_widths[sec_idx][j] = max(section_bar_widths[sec_idx][j], w)
            else:
                section_bar_widths[sec_idx].append(w)

    bar_width = measure(_BAR_FULLWIDTH)[0]

    def _iter_items_with_x(row_items: list, sec_idx: int):
        """按小节对齐后的 x 坐标迭代每个 item"""
        base_dur = base_durations[sec_idx] if sec_idx < len(base_durations) else 1.0
        widths = section_bar_widths.get(sec_idx, [])
        x = pad
        bar_start = None
        bar_idx = 0
        for item in row_items:
            disp, lyric, dur, tied_to, tied_from, midis, tied_midis = item
            if disp == "|":
                if bar_start is not None and bar_idx < len(widths):
                    x = max(x, bar_start + widths[bar_idx] + gap)
                    bar_idx += 1
                yield (x, item)
                x += bar_width + gap
                bar_start = x
            else:
                w = _column_width(disp, dur, base_dur, lyric)
                yield (x, item)
                x += w + gap

    def _has_accidental(disp: DisplayItem | str) -> bool:
        """检查是否有升降号"""
        if disp == "|" or not disp:
            return False
        items = [disp] if isinstance(disp, tuple) else disp
        for it in (items[:4] if isinstance(items, list) else [items]):
            if len(it) > 3 and it[3] != 0:
                return True
        return False

    def _lyric_area(row_items):
        return lyric_height * max((ly.count("\n") + 1 for _, ly, *_ in row_items if ly), default=0)

    def row_height(row_items: list, sec_idx: int, kit: bool) -> int:
        if kit:
            return drums.height(font_size) + _lyric_area(row_items)
        has_acc = any(_has_accidental(d) for d, _, _, _, _, _, _ in row_items if d != "|")
        base = line_height + (max(8, font_size // 2) if has_acc else 0)
        chord_h = max((_chord_height(d) for d, _, _, _, _, _, _ in row_items if isinstance(d, list) and len(d) > 1), default=0)
        base_dur = base_durations[sec_idx] if sec_idx < len(base_durations) else 1.0
        max_beam = 0
        for _, _, dur, _, _, _, _ in row_items:
            if dur is not None and dur > 0:
                max_beam = max(max_beam, _duration_to_beam_level(dur, base_dur))
        beam_extra = max_beam * (beam_spacing + beam_line_height) if max_beam > 0 else 0
        return max(base, chord_h) + beam_extra + _lyric_area(row_items)

    # 小节对齐后每行宽度 = 各小节目标宽度之和 + 小节线
    def _aligned_row_width(sec_idx: int) -> int:
        wds = section_bar_widths.get(sec_idx, [])
        return (len(wds) + 1) * (bar_width + gap) + len(wds) * gap + sum(wds)

    max_w = max((_aligned_row_width(si) for r, si, _kit in rows if r), default=400)
    _prev_s = None
    _section_gaps = 0
    for _r, _si, _kit in rows:
        if not _r:
            continue
        if _prev_s is not None and _si > _prev_s:
            _section_gaps += SECTION_GAP
        _prev_s = _si
    total_h = sum(row_height(r, si, kit) for r, si, kit in rows) + 20 + _section_gaps

    if layout == "horizontal":
        lyric_col_w = max(
            sum(measure(_BAR_FULLWIDTH if d == "|" else ly or "", font_small)[0] + gap
                for d, ly, *_ in r) for r, _si, _kit in rows if r
        ) if rows else 200
        img_w = max_w + 30 + lyric_col_w + pad * 2
    else:
        img_w = max_w + pad * 2
    img_h = total_h + pad * 2
    key = drums.legend_strip(used, font_small, max(4, font_size//5), max_w) if used else None
    if key:
        img_h += key.height

    img = Image.new("RGB", (img_w, img_h), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)

    lyric_col_start = max_w + 30 + pad if layout == "horizontal" else 0

    y = pad
    prev_sec_idx: int | None = None
    for row_items, sec_idx, kit in rows:
        if not row_items:
            y += 10
            continue
        if prev_sec_idx is not None and sec_idx > prev_sec_idx:
            y += SECTION_GAP
        prev_sec_idx = sec_idx
        line_h = row_height(row_items, sec_idx, kit)
        content_h = line_h - _lyric_area(row_items)
        base_dur = base_durations[sec_idx] if sec_idx < len(base_durations) else 1.0

        if kit:
            left = None
            hits = []
            cy = y + content_h//2
            tick = 0.0
            lyric_x = lyric_col_start
            for x, item in _iter_items_with_x(row_items, sec_idx):
                disp, lyric, duration, _to, tied, midis, _ties = item
                if disp == "|":
                    right = x + bar_width//2
                    if left is not None:
                        drums.paste_bar(img, left, cy, right - left, font_size, hits,
                                        paper=True, last=item is row_items[-1])
                    else:
                        drums.clef(draw, right-drums.spacing(font_size), cy, font_size, paper=True)
                    left, tick, hits = right, 0.0, []
                else:
                    center_x = x + _column_width(disp, duration, base_dur, lyric)//2
                    hits.append(drums.Hit(center_x - left, tick, duration, tuple(midis), tied))
                    tick += duration
                    if lyric:
                        pos = (x, y + content_h) if layout == "vertical" else (lyric_x, y)
                        draw.text(pos, lyric, fill="#33404a", font=font_small)
                lyric_x += measure(_BAR_FULLWIDTH if disp == "|" else lyric or "", font_small)[0] + gap
            y += line_h
            continue

        # 收集音符位置与符尾层数，用于绘制符杠（使用小节对齐后的 x）
        note_positions: list[tuple[int, int, int]] = []  # (x, w, beam_level)
        for x_pos, (disp, lyric, dur, _, _, _, _) in _iter_items_with_x(row_items, sec_idx):
            if disp != "|":
                beam_level = _duration_to_beam_level(dur, base_dur) if dur is not None and dur > 0 else 0
                note_positions.append((x_pos, _measure_item(disp, dur, base_dur), beam_level))

        # 绘制音符、增时线、连音弧线、歌词
        sustain_line_thick = max(1, font_size // 12)
        tie_arc_height = max(4, font_size // 5)
        prev_tied_x = prev_tied_w = prev_disp = prev_midis = prev_ys = None
        if layout == "vertical":
            for x, (disp, lyric, dur, tied_to, tied_from, midis, tied_midis) in _iter_items_with_x(row_items, sec_idx):
                if disp != "|" and tied_from and prev_tied_x is not None:
                    curr_ys, _ = _get_note_positions(disp, x, y, content_h)
                    if tied_midis and prev_midis is not None and prev_ys is not None:
                        for m in tied_midis:
                            try:
                                prev_idx = prev_midis.index(m)
                                curr_idx = midis.index(m)
                                arc_y = (prev_ys[prev_idx] + curr_ys[curr_idx]) // 2
                                x1, x2 = prev_tied_x + prev_tied_w, x
                                draw.arc((x1, arc_y - tie_arc_height, x2, arc_y + tie_arc_height), 180, 0, fill=(0, 0, 0), width=max(1, sustain_line_thick))
                            except ValueError:
                                pass
                    else:
                        arc_y = y + content_h // 2
                        x1, x2 = prev_tied_x + prev_tied_w, x
                        draw.arc((x1, arc_y - tie_arc_height, x2, arc_y + tie_arc_height), 180, 0, fill=(0, 0, 0), width=max(1, sustain_line_thick))
                note_w = _draw_note(draw, x, y, disp, font, font_small, content_h, draw_offset_y)
                if disp != "|":
                    if tied_to:
                        prev_tied_x, prev_tied_w = x, note_w
                        prev_ys, _ = _get_note_positions(disp, x, y, content_h)
                        prev_disp, prev_midis = disp, midis
                    else:
                        prev_tied_x = prev_tied_w = prev_disp = prev_midis = prev_ys = None
                # 小节线 | 不重置 prev_tied，以支持跨小节连音
                # 增时线（横线延音）：1- 一条线，1-- 两条线
                if disp != "|" and dur is not None and base_dur > 0 and dur > base_dur:
                    extra = int((dur / base_dur) - 1)
                    sustain_y = y + content_h // 2
                    for i in range(extra):
                        x1 = x + note_w + i * sustain_line_width
                        x2 = x + note_w + (i + 1) * sustain_line_width
                        draw.line([(x1, sustain_y), (x2, sustain_y)], fill=(0, 0, 0), width=max(1, sustain_line_thick))
                if lyric:
                    for line, word in enumerate(lyric.split("\n")):
                        if word:
                            draw.text((x, y + content_h + line * lyric_height), word,
                                      fill=(80, 80, 80), font=font_small)
        else:
            lyric_x = lyric_col_start
            for x, (disp, lyric, dur, tied_to, tied_from, midis, tied_midis) in _iter_items_with_x(row_items, sec_idx):
                if disp != "|" and tied_from and prev_tied_x is not None:
                    curr_ys, _ = _get_note_positions(disp, x, y, content_h)
                    if tied_midis and prev_midis is not None and prev_ys is not None:
                        for m in tied_midis:
                            try:
                                prev_idx = prev_midis.index(m)
                                curr_idx = midis.index(m)
                                arc_y = (prev_ys[prev_idx] + curr_ys[curr_idx]) // 2
                                x1, x2 = prev_tied_x + prev_tied_w, x
                                draw.arc((x1, arc_y - tie_arc_height, x2, arc_y + tie_arc_height), 180, 0, fill=(0, 0, 0), width=max(1, sustain_line_thick))
                            except ValueError:
                                pass
                    else:
                        arc_y = y + content_h // 2
                        x1, x2 = prev_tied_x + prev_tied_w, x
                        draw.arc((x1, arc_y - tie_arc_height, x2, arc_y + tie_arc_height), 180, 0, fill=(0, 0, 0), width=max(1, sustain_line_thick))
                note_w = _draw_note(draw, x, y, disp, font, font_small, content_h, draw_offset_y)
                if disp != "|":
                    if tied_to:
                        prev_tied_x, prev_tied_w = x, note_w
                        prev_ys, _ = _get_note_positions(disp, x, y, content_h)
                        prev_disp, prev_midis = disp, midis
                    else:
                        prev_tied_x = prev_tied_w = prev_disp = prev_midis = prev_ys = None
                if disp != "|" and dur is not None and base_dur > 0 and dur > base_dur:
                    extra = int((dur / base_dur) - 1)
                    sustain_y = y + content_h // 2
                    for i in range(extra):
                        x1 = x + note_w + i * sustain_line_width
                        x2 = x + note_w + (i + 1) * sustain_line_width
                        draw.line([(x1, sustain_y), (x2, sustain_y)], fill=(0, 0, 0), width=sustain_line_thick)
                if disp == "|":
                    draw.text((lyric_x, y), _BAR_FULLWIDTH, fill=(100, 100, 100), font=font_small)
                elif lyric:
                    for line, word in enumerate(lyric.split("\n")):
                        if word:
                            draw.text((lyric_x, y + line * lyric_height), word, fill=(80, 80, 80), font=font_small)
                lyric_x += (measure(_BAR_FULLWIDTH if disp == "|" else (lyric or ""), font_small)[0]) + gap

        # 绘制符杠：按小节分组，每组内找连续符尾组并画线
        bar_groups: list[list[tuple[int, int, int]]] = []
        current: list[tuple[int, int, int]] = []
        pos_idx = 0
        for disp, _, _, _, _, _, _ in row_items:
            if disp == "|":
                if current:
                    bar_groups.append(current)
                    current = []
            else:
                if pos_idx < len(note_positions):
                    current.append(note_positions[pos_idx])
                    pos_idx += 1
        if current:
            bar_groups.append(current)

        # 对每个小节内的音符找连续符尾组
        beam_base_y = y + content_h - beam_spacing  # 第一层符杠 y（符杠在音符下方）
        for bar_notes in bar_groups:
            i = 0
            while i < len(bar_notes):
                if bar_notes[i][2] < 1:
                    i += 1
                    continue
                j = i
                while j < len(bar_notes) and bar_notes[j][2] >= 1:
                    j += 1
                group = bar_notes[i:j]
                max_level = max(n[2] for n in group)
                for level in range(1, max_level + 1):
                    # 该层有符尾的音符范围
                    sub = [(nx, nw, bl) for nx, nw, bl in group if bl >= level]
                    if not sub:
                        continue
                    x1 = sub[0][0]
                    x2 = sub[-1][0] + sub[-1][1]
                    by = int(beam_base_y + (level - 1) * (beam_spacing + beam_line_height))
                    draw.line([(x1, by), (x2, by)], fill=(0, 0, 0), width=max(1, beam_line_height))
                i = j

        y += line_h

    if key:
        img.paste(key, (pad, img_h - pad - key.height))
    return img


def render_to_image(
    score: ParsedScore,
    output_path: str | Path,
    layout: str = "vertical",
    font_size: int = 24,
) -> Path:
    """
    渲染带歌词的简谱为 JPG 文件。
    layout: "vertical" 上下布局（谱在上词在下），"horizontal" 左右布局（谱在左词在右）
    """
    img = render_to_pil(score, layout=layout, font_size=font_size)
    out = Path(output_path)
    if out.suffix.lower() not in (".jpg", ".jpeg"):
        out = out.with_suffix(".jpg")
    img.save(str(out), "JPEG", quality=90)
    return out

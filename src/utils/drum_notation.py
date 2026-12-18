"""Five-line kit notation, shared by the editor, print pages and legacy image export."""
from functools import lru_cache
from math import ceil, floor
from typing import NamedTuple

from PIL import Image, ImageDraw, ImageFont

from src.utils.i18n import _


class Key(NamedTuple):
    step: int  # half-spaces down from the top line
    shape: str
    name: str
    short: str


# These are the MIDI keys in the bundled kit. Position determines the drum,
# notehead shape distinguishes cymbals and alternate strokes on the same line.
KIT = {
    36: Key(7, "oval", "底鼓", "BD"),
    35: Key(8, "oval", "底鼓 2", "BD2"),
    38: Key(3, "oval", "军鼓", "SD"),
    40: Key(3, "ring", "电军鼓", "ES"),
    37: Key(3, "cross", "敲边", "Rim"),
    42: Key(-1, "cross", "闭镲", "HH"),
    46: Key(-1, "open", "开镲", "OH"),
    44: Key(9, "cross", "脚踩镲", "Ped"),
    49: Key(-2, "cross", "吊镲", "Cr1"),
    57: Key(-2, "diamond", "吊镲 2", "Cr2"),
    51: Key(0, "cross", "叮叮镲", "Rd"),
    59: Key(1, "cross", "叮叮镲 2", "Rd2"),
    53: Key(0, "diamond", "镲帽", "Bell"),
    52: Key(-2, "triangle", "中国镲", "Ch"),
    55: Key(-1, "diamond", "水镲", "Sp"),
    50: Key(0, "oval", "高嗵鼓", "T1"),
    48: Key(1, "oval", "中高嗵鼓", "T2"),
    47: Key(2, "oval", "中嗵鼓", "T3"),
    45: Key(4, "oval", "低嗵鼓", "T4"),
    43: Key(5, "oval", "高落地嗵", "FT1"),
    41: Key(6, "oval", "落地嗵", "FT"),
    39: Key(3, "triangle", "拍手", "Clp"),
    31: Key(4, "cross", "击棒", "Stk"),
    28: Key(4, "diamond", "拍击", "Slp"),
}
_RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


class Hit(NamedTuple):
    x: int  # note centre, relative to the start of this measure
    tick: float
    duration: float
    midis: tuple[int, ...]
    tied: bool = False


def parts(score):
    return tuple(frozenset(i for i, name in instruments.items() if name == "drums")
                 for instruments in score.section_part_instruments)


def key(midi):
    if midi in KIT:
        return KIT[midi]
    return Key(4, "square", f"MIDI {midi}", f"#{midi}")


def ordered(notes):
    used = set(notes)
    return [k for k in KIT if k in used] + sorted(used.difference(KIT))


def label(midi):
    return _(key(midi).name)


def spacing(size):
    return max(6, round(size * .405))


def height(size):
    return ceil(spacing(size) * 10.9)


def staff_offset(size):
    return round(7.3*spacing(size)) - height(size)//2


def _style(paper):
    return (("#ffffff", "#121e2a", "#105561", "#758995") if paper else
            ("#101925", "#e4eef8", "#63ddd3", "#546f85"))


def _head(draw, x, y, g, drum, paper, hollow=False):
    bg, ink, cymbal, rule = _style(paper)
    shape = drum.shape
    color = ink if shape in ("oval", "ring") else cymbal
    pen = max(1, round(g*.19))
    if drum.step <= -2:
        draw.line((x-.9*g, y, x+.9*g, y), fill=ink, width=max(1, round(g*.105)))
    if shape in ("oval", "ring"):
        # A slightly tilted oval with a light interior for half / whole notes.
        points = [(-.6, .12), (-.55, -.12), (-.33, -.35), (.07, -.48), (.41, -.44),
                  (.61, -.23), (.61, .04), (.44, .29), (.08, .47), (-.34, .47), (-.57, .32)]
        draw.polygon([(x+dx*g, y+dy*g) for dx, dy in points], fill=color)
        if hollow or shape == "ring":
            draw.ellipse((x-.34*g, y-.21*g, x+.34*g, y+.21*g), fill=bg)
        if shape == "ring":
            draw.line((x-.52*g, y+.54*g, x+.52*g, y-.54*g), fill=color, width=pen)
    elif shape in ("cross", "open"):
        if hollow:
            # Sustained cymbals need to read as half notes even when they do
            # not share a stem with a drum. Keep the open-hat mark above.
            draw.ellipse((x-.66*g, y-.66*g, x+.66*g, y+.66*g), fill=bg, outline=color,
                         width=max(1, round(.13*g)))
        for sign in (-1, 1):
            draw.line((x-.49*g, y-sign*.48*g, x+.49*g, y+sign*.48*g), fill=color, width=pen)
        if shape == "open":
            draw.ellipse((x-.36*g, y-1.57*g, x+.36*g, y-.85*g), fill=bg, outline=color, width=pen)
    else:
        vertices = {"diamond": ((0, -.6), (.58, 0), (0, .6), (-.58, 0)),
                    "triangle": ((0, -.58), (.6, .43), (-.6, .43)),
                    "square": ((-.44, -.44), (.44, -.44), (.44, .44), (-.44, .44))}[shape]
        draw.polygon([(x+dx*g, y+dy*g) for dx, dy in vertices],
                     fill=bg if hollow else color, outline=color, width=pen)


_BASES = (4, 2, 1, .5, .25, .125, .0625)


@lru_cache(maxsize=128)
def _rhythm(duration):
    """Return beam count, augmentation dots, triplet flag and undotted duration."""
    base, dots, triple = duration, 0, False
    for n in _BASES:
        if abs(duration - 1.5*n) < 1e-6:
            base, dots = n, 1
            break
        if abs(duration - 1.75*n) < 1e-6:
            base, dots = n, 2
            break
        if abs(duration - n*2/3) < 1e-6:
            base, triple = n, True
            break
    levels = sum(base <= n + 1e-7 for n in (.5, .25, .125, .0625))
    return levels, dots, triple, base


@lru_cache(maxsize=128)
def durations(duration):
    """Split e.g. 2½ into 2 + ½, keeping dotted values and triplets intact."""
    pieces = []
    remaining = duration
    while remaining >= _BASES[-1]:
        _, dots, triple, base = _rhythm(remaining)
        if dots or triple or any(abs(base - n) < 1e-6 for n in _BASES):
            break
        piece = next(n for n in _BASES if n < remaining)
        pieces.append(piece)
        remaining -= piece
    return (*pieces, remaining)


def _rest(draw, x, y, g, base, levels, ink):
    pen = max(1, round(.18*g))
    if base >= 2:
        line = y - g if base >= 4 else y - .5*g
        draw.rectangle((x-.68*g, line, x+.68*g, line+.5*g), fill=ink)
    elif not levels:
        draw.line([(x+dx*g, y+dy*g) for dx, dy in (
            (-.32, -1.45), (.35, -.5), (-.18, .04), (.35, .78), (-.27, .55),
            (-.48, .84), (-.08, 1.38))], fill=ink, width=max(1, round(.31*g)), joint="curve")
    else:
        top = y - .8*g - (levels-1)*.43*g
        draw.line((x+.49*g, top, x-.26*g, y+1.04*g), fill=ink, width=pen)
        for i in range(levels):
            cy = top + i*.62*g
            draw.ellipse((x-.54*g, cy-.21*g, x-.02*g, cy+.32*g), fill=ink)
            draw.line((x-.27*g, cy+.27*g, x+.43*g-i*.12*g, cy+.07*g), fill=ink, width=pen)


def _groups(hits):
    """Group adjacent eighths and subdivisions by beat, respecting rests and tuplets."""
    group = []
    for hit in hits:
        levels, _, triple, _base = _rhythm(hit.duration)
        if group and (not hit.midis or not levels or
                      floor(hit.tick + 1e-6) != floor(group[0].tick + 1e-6) or
                      triple != _rhythm(group[0].duration)[2]):
            yield group
            group = []
        if not hit.midis or not levels:
            yield [hit]
        else:
            group.append(hit)
    if group:
        yield group


@lru_cache(maxsize=24)
def _number_font(size):
    for name in ("C:/Windows/Fonts/consolab.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _bar(width, size, hits, paper, last):
    # Supersample one bar at a time. Integer dimensions keep adjacent tiles seamless.
    scale = 3 if size <= 40 else 2
    g, w, h = spacing(size)*scale, width*scale, height(size)*scale
    bg, ink, cymbal, rule = _style(paper)
    image = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(image)
    y = round(7.3*g)
    thin = max(1, round(.09*g))
    thick = max(1, round(.145*g))
    for i in range(-2, 3):
        draw.line((0, y+i*g, w, y+i*g), fill=rule, width=thin)
    draw.line((thin//2, y-2*g, thin//2, y+2*g), fill=ink, width=thick)
    if last:
        draw.line((w-1-thin//2, y-2*g, w-1-thin//2, y+2*g), fill=ink, width=thick)

    def level(midi):
        return y + (key(midi).step - 4)*g/2

    last_x = None
    for group in _groups(hits):
        # One rhythm per notated column. A common stem joins simultaneous hits.
        top = min((level(m) for hit in group for m in hit.midis), default=y)
        beam_y = min(y - 3.1*g, top - 2.6*g)
        stems = []
        for hit in group:
            levels, dots, triple, base = _rhythm(hit.duration)
            x = hit.x*scale
            if not hit.midis:
                if len(hits) == 1 and base == 4:
                    x = w//2
                _rest(draw, x, y, g, base, levels, ink)
            else:
                stem_x = x+.49*g
                bottom = max(level(m) for m in hit.midis)
                if base < 4:
                    draw.line((stem_x, bottom, stem_x, beam_y), fill=ink, width=thick)
                    stems.append((stem_x, levels))
                previous = None
                for m in sorted(hit.midis, key=level, reverse=True):
                    cy = level(m)
                    # Seconds on a single stem need opposite sides of the stem.
                    shift = .97*g if previous is not None and previous - cy < .96*g else 0
                    _head(draw, x+shift, cy, g, key(m), paper, base >= 2)
                    previous = None if shift else cy
                    if m not in KIT:
                        draw.text((x, cy+g), str(m), anchor="mm", font=_number_font(round(g)), fill=ink)
                if hit.tied:
                    left = 0 if last_x is None else last_x + .6*g
                    if left < x-.55*g:
                        draw.arc((left, bottom, x-.55*g, bottom+1.35*g), 0, 180, fill=ink, width=thick)
            for i in range(dots):
                cx = x + g*(1 + .48*i)
                cy = level(hit.midis[0]) if hit.midis else y
                if abs((cy-y)/g - round((cy-y)/g)) < .01:
                    cy -= .5*g
                draw.ellipse((cx-.16*g, cy-.16*g, cx+.16*g, cy+.16*g), fill=ink)
            last_x = x

        # Shared beams, secondary beamlets and flags on isolated short hits.
        for i, (x, count) in enumerate(stems):
            for j in range(count):
                by = beam_y + j*.63*g
                if len(stems) == 1:
                    draw.line([(x, by), (x+.62*g, by+.58*g), (x+.75*g, by+1.05*g),
                               (x+.55*g, by+1.48*g)], fill=ink, width=round(.29*g), joint="curve")
                    continue
                if i+1 < len(stems) and stems[i+1][1] > j:
                    end = stems[i+1][0]
                elif i and stems[i-1][1] > j:
                    continue
                else:
                    end = x + (-.94 if i else .94)*g
                draw.line((x, by, end, by), fill=ink, width=max(1, round(g*.4)))
        if stems and _rhythm(group[0].duration)[2]:
            draw.text(((stems[0][0] + stems[-1][0])/2, beam_y-.89*g), "3",
                      anchor="mm", font=_number_font(round(1.1*g)), fill=ink)

    return image.resize((width, height(size)), _RESAMPLE)


_cached_bar = lru_cache(maxsize=96)(_bar)


def paste_bar(image, x, cy, width, size, hits, *, paper=False, last=False):
    if width < 1 or x >= image.width or x + width <= 0:
        return
    top = cy - height(size) // 2
    if top >= image.height or top + height(size) <= 0:
        return
    hits = tuple(hits)
    if width > 4096:
        # Wide free-time measures can span many screens. Keep surrounding beat
        # groups for the beams, but never allocate a whole-score strip.
        start = max(0, -x - 12 * size)
        end = min(width, image.width - x + 12 * size)
        hits = tuple(h._replace(x=h.x - start) for h in hits if start <= h.x <= end)
        x, width, last = x + start, end - start, last and end == width
    render = _cached_bar if width * height(size) < 250_000 else _bar
    image.paste(render(width, size, hits, paper, last), (x, top))


def clef(draw, x, cy, size, *, paper=False):
    """Neutral percussion clef, kept in the frozen label gutter."""
    g = spacing(size)
    center = cy + staff_offset(size)
    color = _style(paper)[1 if paper else 2]
    for shift in (-.32, .32):
        a = round(x + (shift - .15)*g)
        draw.rectangle((a, center-g, a+max(1, round(g*.3))-1, center+g), fill=color)


@lru_cache(maxsize=96)
def legend_symbol(midi, space, *, paper):
    """Small staff excerpt for a printed key or the on-screen legend."""
    g = space * 3
    bg, ink, cymbal, rule = _style(paper)
    image = Image.new("RGB", (5*g, 10*g), bg)
    draw = ImageDraw.Draw(image)
    for i in range(3, 8):
        draw.line((0, i*g, image.width, i*g), fill=rule, width=max(1, round(.12*g)))
    drum = key(midi)
    _head(draw, image.width/2, 5*g+(drum.step-4)*g/2, g, drum, paper)
    return image.resize((5*space, 10*space), _RESAMPLE)


def legend_strip(notes, font, space, width):
    """A compact key for the notes actually present in this score."""
    keys = ordered(notes)
    labels = [label(m) for m in keys]

    def sizes():
        return [font.getbbox(name)[2] + space*9 for name in labels]

    sizes_px = sizes()
    if sum(sizes_px) > width:
        labels = [key(m).short for m in keys]
        sizes_px = sizes()
    sheet = Image.new("RGB", (max(1, sum(sizes_px)), space * 10), "white")
    draw = ImageDraw.Draw(sheet)
    x = 0
    for midi, name, size in zip(keys, labels, sizes_px):
        sheet.paste(legend_symbol(midi, space, paper=True), (x + space, 0))
        draw.text((x + space*7, space*5), name, anchor="lm", fill="#324e60", font=font)
        x += size
    sheet.thumbnail((width, sheet.height), _RESAMPLE)
    return sheet

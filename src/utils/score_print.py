"""Paginated A4 scores. Layout is independent of screen DPI and preview zoom."""
from dataclasses import dataclass
from itertools import groupby
from math import floor
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from src.core.parser import _tonality_to_semitones
from src.utils import drum_notation as drums
from src.utils.i18n import _
from src.utils.renderer import PreviewLayout, PreviewNotation, _preview_font


DPI = 300


def mm(value):
    return round(value * DPI / 25.4)


WIDTH, HEIGHT = mm(210), mm(297)
MARGIN, TOP, BOTTOM = mm(10), mm(19), HEIGHT - mm(15)
BODY_WIDTH, BODY_HEIGHT = WIDTH - 2 * MARGIN, BOTTOM - TOP
GAP, CHANGE = mm(2.8), mm(5)
_RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


def _signature(settings):
    keys = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
    key = keys[_tonality_to_semitones(settings.tonality) % 12]
    meter = "" if settings.no_bar_check else f"    {settings.beat_numerator}/{settings.beat_denominator}"
    return f"1 = {key}{meter}    {settings.bpm} BPM"


@dataclass(frozen=True)
class System:
    first: int
    last: int
    signature: str
    top: int
    width: int
    height: int
    gaps: int

    @property
    def scaled_size(self):
        factor = min(1.0, BODY_WIDTH / self.width, BODY_HEIGHT / self.height)
        return max(1, round(self.width * factor)), max(1, round(self.height * factor))


def _pages(systems):
    """Minimize page count, then balance vertical whitespace, including the last page."""
    count = len(systems)
    cost = [(0, 0)] * (count + 1)
    ends = [count] * count
    for i in range(count - 1, -1, -1):
        used = 0
        for j in range(i, count):
            if j != i:
                used += GAP + (CHANGE if systems[j].signature != systems[j - 1].signature else 0)
            used += systems[j].scaled_size[1]
            if used > BODY_HEIGHT:
                break
            pages, penalty = cost[j + 1]
            candidate = (pages + 1, penalty + (BODY_HEIGHT - used) ** 2)
            if i == j or candidate < cost[i]:
                cost[i], ends[i] = candidate, j + 1
    start = 0
    while start < count:
        stop = ends[start]
        yield systems[start:stop]
        start = stop


def _system_image(layout, system, row_gap):
    """Scale a single oversize measure without allocating a score-size bitmap."""
    w, h = system.scaled_size
    if (w, h) == (system.width, system.height):
        return layout.render(0, system.top, w, h + system.gaps * row_gap, row_gap=row_gap)
    result = Image.new("RGB", (w, h), "white")
    step = 2048
    for y in range(0, system.height, step):
        y1 = min(y + step, system.height)
        t, b = round(y * h / system.height), round(y1 * h / system.height)
        for x in range(0, system.width, step):
            x1 = min(x + step, system.width)
            l, r = round(x * w / system.width), round(x1 * w / system.width)
            if r > l and b > t:
                tile = layout.render(x, system.top + y, x1 - x, y1 - y)
                result.paste(tile.resize((r-l, b-t), _RESAMPLE), (l, t))
    return result


@dataclass
class PrintPlan:
    title: str
    layout: PreviewLayout
    pages: list[list[System]]
    drum_keys: tuple[int, ...] = ()

    def render(self, index):
        """Rasterize just one full-resolution page, shared by PDF, JPG and print preview."""
        page = self.pages[index]
        image = Image.new("RGB", (WIDTH, HEIGHT), "white")
        draw = ImageDraw.Draw(image)
        accent, ink, muted = "#115E66", "#142C3B", "#3D5365"
        heading = _preview_font(mm(4.7), "lyric")
        info = _preview_font(mm(3.1), "digit")
        small = _preview_font(mm(2.8), "digit")
        left, right = MARGIN, WIDTH - MARGIN
        signature = page[0].signature
        title = self.title.replace("\n", " ").strip()[:160]
        limit = BODY_WIDTH - draw.textlength(signature, font=info) - mm(6)
        if draw.textlength(title, font=heading) > limit:
            while title and draw.textlength(title + "…", font=heading) > limit:
                title = title[:-1]
            title += "…"
        draw.text((left, mm(11.5)), title, fill=ink, font=heading, anchor="lm")
        draw.text((right, mm(11.7)), signature, fill=accent, font=info, anchor="rm")
        draw.line((left, mm(16), right, mm(16)), fill=accent, width=3)
        draw.line((left, HEIGHT-mm(12.5), right, HEIGHT-mm(12.5)), fill="#9AAFB9", width=2)
        draw.text((left, HEIGHT-mm(9)), f"{page[0].first:03} – {page[-1].last:03}",
                  fill=muted, font=small, anchor="lm")
        draw.text((right, HEIGHT-mm(9)), f"{index + 1:02} / {len(self.pages):02}",
                  fill=accent, font=small, anchor="rm")
        if self.drum_keys:
            key = drums.legend_strip(self.drum_keys, _preview_font(mm(2.55), "lyric"), 7,
                                     BODY_WIDTH - mm(45))
            image.paste(key, ((WIDTH-key.width)//2, HEIGHT-mm(8.5)-key.height//2))

        changes = sum(a.signature != b.signature for a, b in zip(page, page[1:]))
        spare = BODY_HEIGHT - sum(s.scaled_size[1] for s in page) - changes * CHANGE
        # Keep short scores at the top. Avoid scattering two sparse lines over an entire page.
        intervals = len(page) - 1
        row_count = sum(s.gaps for s in page)
        row_gap = min(mm(2.5), (spare - intervals * GAP) // max(1, row_count + 4 * intervals))
        spacing = min(mm(12), (spare - row_gap * row_count) // intervals) if intervals else 0
        y = TOP
        for i, system in enumerate(page):
            if i and system.signature != page[i-1].signature:
                draw.text((left, y), system.signature, fill=accent, font=small, anchor="lt")
                y += CHANGE
            block = _system_image(self.layout, system, row_gap)
            image.paste(block, (left, y))
            y += block.height + spacing
        return image


def make_plan(notation: PreviewNotation, title: str, names=None, *, font_pt=8.0, extra_mm=2.0,
              hidden=()) -> PrintPlan:
    """Only interior note gaps expand. Round the user-supplied physical limit down."""
    if not (7 <= font_pt <= 16 and 0 <= extra_mm <= 6):
        raise ValueError(_("字号须为 7–16 磅，额外间距上限须为 0–6 毫米。"))
    size = round(font_pt * DPI / 72)
    max_extra = floor(extra_mm * DPI / 25.4)
    layout = notation.paper(size, BODY_WIDTH, names or {}, max_extra, hidden)
    if not any(bar.part_indices for bar in layout.bars):
        raise ValueError(_("没有可导出的声部。"))
    systems = []
    for top, group in groupby(layout.bars, key=lambda bar: bar.top):
        bars = list(group)
        start, end = bars[0], bars[-1]
        signature = _signature(notation.settings[min(start.section, len(notation.settings)-1)])
        width, height = end.right + max(1, round(size * 10 / 18)), end.bottom - top
        gaps = max(0, len(start.staff_tops) - 1) if width <= BODY_WIDTH and height <= BODY_HEIGHT else 0
        systems.append(System(start.number, end.number, signature, top, width, height, gaps))
    drum_keys = {m for pi, keys in notation.drum_keys.items() if pi not in hidden for m in keys}
    return PrintPlan(title, layout, list(_pages(systems)), tuple(drums.ordered(drum_keys)))


def output_paths(path, count):
    path = Path(path)
    if path.suffix.lower() == ".pdf" or count == 1 and path.suffix.lower() in (".jpg", ".jpeg"):
        return [path]
    if path.suffix.lower() not in (".jpg", ".jpeg"):
        raise ValueError(_("请选择 PDF 或 JPG 文件。"))
    return [path.with_name(f"{path.stem}-{n:03}{path.suffix}") for n in range(1, count + 1)]


def export(plan: PrintPlan, path, *, progress=None, cancelled=None, overwrite=False):
    """Stage the entire job before publishing any pages. Failed/cancelled jobs keep existing files."""
    count = len(plan.pages)
    paths = output_paths(path, count)
    is_pdf = paths[0].suffix.lower() == ".pdf"

    def check():
        if cancelled and cancelled():
            raise InterruptedError

    def check_existing():
        if not overwrite:
            for output in paths:
                if output.exists():
                    raise FileExistsError(str(output))

    check_existing()
    check()
    with TemporaryDirectory(dir=paths[0].parent, prefix=".choir-") as tmp:
        staged = [Path(tmp) / p.name for p in paths]
        if is_pdf:
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.utils import ImageReader
            from reportlab.pdfgen.canvas import Canvas
            pdf = Canvas(str(staged[0]), pagesize=A4, pageCompression=1)
            pdf.setTitle(plan.title)
            pdf.setCreator("ASCII Choir")
            pdf.setAuthor("ASCII Choir")
        for i, systems in enumerate(plan.pages):
            check()
            with plan.render(i) as sheet:
                if is_pdf:
                    key = f"page-{i+1}"
                    pdf.bookmarkPage(key)
                    pdf.addOutlineEntry(f"{systems[0].first:03} – {systems[-1].last:03}", key)
                    pdf.drawImage(ImageReader(sheet), 0, 0, width=A4[0], height=A4[1])
                    pdf.showPage()
                else:
                    sheet.save(staged[i], format="JPEG", quality=96, subsampling=0, dpi=(DPI, DPI))
            if progress:
                progress(i + 1, count)
        check()
        if is_pdf:
            pdf.save()
        check()
        check_existing()
        for src, dest in zip(staged, paths):
            src.replace(dest)
    return paths

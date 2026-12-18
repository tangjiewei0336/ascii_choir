from pathlib import Path
import re

from PIL import Image
import pytest

from src.core.parser import parse
from src.utils.renderer import PreviewNotation, _Measure, _justify, _print_systems
from src.utils.score_print import (
    BODY_HEIGHT, BODY_WIDTH, CHANGE, GAP, HEIGHT, WIDTH, export, make_plan, output_paths,
)


def sample(n=1, parts=2):
    lines = ["& |" + "1_ 2_ 3 4 5|" * n for _ in range(parts)]
    return PreviewNotation(parse("\\tonality{-3}\n\\bpm{189}\n" + "\n".join(lines)))


def test_spacing_cap_applies_per_interval_and_keeps_bar_edges():
    bars = [_Measure(1, 100, {0: 10, 1: 35, 2: 55, 3: 75}, {}, 4),
            _Measure(2, 60, {0: 10, 1: 40}, {}, 2)]
    assert _justify(bars, 400, 0) == bars
    assert _justify(bars, 159, 10) == bars
    for available in range(160, 240):
        expanded = _justify(bars, available, 7)
        assert sum(b.width for b in expanded) == min(available, 160 + 4 * 7)
        extras = []
        for a, b in zip(bars, expanded):
            shifts = [b.centers[t] - a.centers[t] for t in a.centers]
            assert shifts[0] == 0 and b.width - a.width == shifts[-1]
            extras.extend(y-x for x, y in zip(shifts, shifts[1:]))
        assert 0 <= min(extras) <= max(extras) <= 7
        assert max(extras) - min(extras) <= 1
    sparse = _Measure(3, 60, {0: 10}, {}, 1)
    assert _justify([sparse], 1000, 50) == [sparse]


def test_balanced_lines_and_no_split_measures():
    bars = [_Measure(i, 100, {0: 13, 1: 75}, {}, 2) for i in range(6)]
    groups = list(_print_systems(bars, 500, 12))
    assert [len(line) for line in groups] == [3, 3]
    assert all(b.width == 112 for group in groups for b in group)
    plan = make_plan(sample(96, 5), "曲名", {0: "主唱", 1: "和声"})
    assert len(plan.pages) > 1
    assert [n for page in plan.pages for s in page for n in range(s.first, s.last+1)] == list(range(1, 97))
    for page in plan.pages:
        changes = sum(a.signature != b.signature for a, b in zip(page, page[1:]))
        h = sum(s.scaled_size[1] for s in page)
        assert h + (len(page)-1) * GAP + changes * CHANGE <= BODY_HEIGHT
        assert all(s.scaled_size[0] <= BODY_WIDTH for s in page)


def test_paper_and_continuous_preview_are_independent():
    notation = sample(50, 3)
    continuous = notation.layout(20, 620, hidden_tracks={1})
    wider = notation.layout(20, 3100, hidden_tracks={1})
    assert continuous.bars == wider.bars
    assert len({bar.top for bar in continuous.bars}) == 1
    assert continuous.width > 3100 and continuous.bars[-1].part_indices == (0, 2)
    paper = make_plan(notation, "test").layout
    assert paper.bars[0].part_indices == (0, 1, 2)
    assert len({bar.top for bar in paper.bars}) > 1
    visible = make_plan(notation, "test", hidden={1}).layout
    assert visible.bars[-1].part_indices == (0, 2)
    with pytest.raises(ValueError):
        make_plan(notation, "none", hidden={0, 1, 2})
    for key in (dict(font_pt=6), dict(extra_mm=-.1), dict(extra_mm=float("nan"))):
        with pytest.raises(ValueError):
            make_plan(notation, "bad", **key)


def test_print_keys_change_and_oversize_bars_scale_as_one_system():
    notes = PreviewNotation(parse("\\bpm{100}\n& |1---|\n\n\\bpm{135}\n& |2---|"))
    plan = make_plan(notes, "tempo")
    assert len(plan.pages) == 1 and len(plan.pages[0]) == 2
    assert plan.pages[0][0].signature != plan.pages[0][1].signature
    assert plan.render(0).size == (2480, 3508)
    long_bar = PreviewNotation(parse("\\no_bar_check\n& |" + "1 " * 95 + "|2---|"))
    plan = make_plan(long_bar, "long")
    wide = plan.pages[0][0]
    assert wide.first == wide.last == 1 and wide.width > BODY_WIDTH
    assert wide.scaled_size[0] == BODY_WIDTH
    assert plan.render(0).getpixel((0, 0)) == (255, 255, 255)


def test_pdf_jpg_page_sizes_names_and_no_partial_publication(tmp_path):
    pytest.importorskip("reportlab")
    plan = make_plan(sample(25, 5), "合唱", font_pt=14)
    pages = len(plan.pages)
    assert pages > 1
    target = tmp_path / "曲.pdf"
    assert export(plan, target) == [target]
    content = target.read_bytes()
    assert content.startswith(b"%PDF-")
    assert len(re.findall(rb"/Type\s*/Page\b", content)) == pages
    box = re.search(rb"/MediaBox\s*\[([^\]]+)\]", content)
    assert list(map(float, box[1].split())) == pytest.approx([0, 0, 210*72/25.4, 297*72/25.4])
    with pytest.raises(FileExistsError):
        export(plan, target)
    updates = []
    with pytest.raises(InterruptedError):
        export(plan, target, overwrite=True, progress=lambda i, n: updates.append(i),
               cancelled=lambda: bool(updates))
    assert updates == [1] and target.read_bytes() == content
    jpg = tmp_path / "曲.jpg"
    names = output_paths(jpg, pages)
    assert names[0].name == "曲-001.jpg" and output_paths(jpg, 1) == [jpg]
    with pytest.raises(InterruptedError):
        export(plan, jpg, progress=lambda i, n: updates.append(i), cancelled=lambda: len(updates) > 1)
    assert list(tmp_path.iterdir()) == [target]
    assert export(plan, jpg) == names
    for name in names:
        with Image.open(name) as image:
            assert image.size == (WIDTH, HEIGHT) and image.info["dpi"] == (300, 300)
    with pytest.raises(ValueError):
        output_paths(Path("wrong.bin"), 1)

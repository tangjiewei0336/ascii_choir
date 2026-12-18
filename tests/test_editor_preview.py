"""分辨率、歌词排版和导出路径测试，不创建 Tk 窗口。"""
from copy import deepcopy

from PIL import Image, ImageDraw
import pytest

from src.core.parser import parse
from src.core.validator import validate
from src.audio.audio_cache import cache_key_play
from src.ui.score_preview import PreviewDocument
from src.utils import renderer
from src.utils.bar_editor import BarBook
from src.utils.track_visibility import hidden_tracks, visibility_edits, visibility_mapping, without_visibility
from src.voice.synthv_project import score_tracks


DUET = r"""\lyrics{きゃ/天空/うた}{0}{sv:teto}
\lyrics{你/好/世界/呀}{1}{sv:gumi}
& |1- 3 5|
& |1 2 3 4|"""


@pytest.fixture
def glyphs(monkeypatch):
    """捕获文字的实际边框，兼容不同操作系统的字体度量。"""
    positions = {}
    original = ImageDraw.ImageDraw.text
    mask_for = renderer._glyph
    bitmap = ImageDraw.ImageDraw.bitmap
    masks = {}

    def glyph(font, text):
        mask = mask_for(font, text)
        masks[id(mask)] = text
        return mask

    def stamp(draw, pos, mask, *args, **kwargs):
        x, y = pos
        positions[masks[id(mask)]] = (x, y, x + mask.width, y + mask.height, kwargs["fill"])
        return bitmap(draw, pos, mask, *args, **kwargs)

    def record(draw, pos, text, *args, **kwargs):
        x, y = pos
        left, top, right, bottom = kwargs["font"].getbbox(text)
        positions[text] = (x + left, y + top, x + right, y + bottom, kwargs["fill"])
        return original(draw, pos, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    monkeypatch.setattr(renderer, "_glyph", glyph)
    monkeypatch.setattr(ImageDraw.ImageDraw, "bitmap", stamp)
    return positions


@pytest.mark.parametrize("size", [18, 27, 36, 54])
def test_cjk_alignment_and_color(glyphs, size):
    score = parse(DUET)
    before = deepcopy(score)
    image = renderer.render_to_pil(score, font_size=size, preview=True)
    assert image.getpixel((0, 0)) == (16, 25, 37)
    assert glyphs["P0"][-1] == glyphs["01"][-1] == "#849ab4"
    assert glyphs["きゃ"][-1] == glyphs["天空"][-1] == "#63ddd3"
    assert glyphs["3"][-1] == "#e4eef8"
    # 同一拍位的歌词居中对齐，即使上声部有两拍的长音。
    def center(word):
        left, _, right, *_ = glyphs[word]
        return (left + right) // 2

    assert center("きゃ") == center("你")
    assert center("天空") == center("世界") == center("3")
    for row in (("きゃ", "天空", "うた"), ("你", "好", "世界", "呀")):
        for a, b in zip(row, row[1:]):
            assert glyphs[a][2] < glyphs[b][0]
    assert glyphs["天空"][3] < glyphs["P1"][1]
    assert score == before


def test_zoom_and_wrap_keep_bars_intact(glyphs):
    score = parse("& |1 2 3 4|5 6 7 1.|1 2 3 4|")
    small = renderer.render_to_pil(score, font_size=18, preview=True, preview_width=600)
    large = renderer.render_to_pil(score, font_size=36, preview=True, preview_width=1200)
    assert large.width == 2 * small.width
    assert large.height == 2 * small.height
    narrow = renderer.render_to_pil(score, font_size=18, preview=True, preview_width=288)
    assert narrow.width <= 288 and narrow.height > small.height
    assert glyphs["01"][1] == glyphs["02"][1] < glyphs["03"][1]


def test_preview_visibility_metadata_preserves_other_comments_and_caches():
    body = "// @track 0 声部\r\n// @hide 2 example\r\n" + DUET + " // @hide 1"
    source = "\ufeff" + body
    edits = visibility_edits(source, {0, 3})
    assert edits == [(1, 1, "// @hide 0 3\r\n")]
    source = "// @hide P0, p3，5\r\n" + body.replace("// @hide 2", "  //@hide 4\r\n// @hide 2")
    assert hidden_tracks(source) == {0, 3, 4, 5}
    assert without_visibility(source) == body
    updated = source
    for start, end, text in visibility_edits(source, {3, 1}):
        updated = updated[:start] + text + updated[end:]
    assert updated == "// @hide 1 3\r\n" + body
    assert visibility_edits(updated, {1, 3}) == []
    assert visibility_mapping(source, updated)(source.index("|1 2")) == updated.index("|1 2")
    assert visibility_mapping(source, updated + " 2---|") is None
    assert cache_key_play(updated, "", 44100) == cache_key_play(body, "", 44100)
    assert score_tracks(updated, None) == score_tracks(body, None)


def test_preview_hidden_tracks_leave_real_indices_and_export_untouched(tmp_path, glyphs):
    source = "// @track 0 主唱\n// @track 1 和声\n// @hide 0 2\n" + DUET + "\n& |3---|\n& |5---|"
    doc = PreviewDocument.build(source, tmp_path, 18, 600)
    assert doc.part_count == 4 and doc.hidden == {0, 2}
    layout = doc.layout
    layout.render(0, 0, layout.width, layout.height)
    bar, = layout.bars
    assert bar.part_indices == (1, 3)
    assert {"P1", "P3", "和声", "世界"} <= glyphs.keys()
    assert not {"P0", "P2", "主唱", "天空"}.intersection(glyphs)
    assert bar.part_at(bar.staff_tops[1] + 1) == 3
    assert doc.locate(bar, 3)[0] == source.index("|5")
    assert doc.locate(bar, 0) is None
    glyphs.clear()
    renderer.render_to_pil(doc.score)
    assert {"天空", "世界"} <= glyphs.keys()


def test_visibility_between_parts_does_not_create_a_new_section(tmp_path):
    source = "& |1---|\n  // @hide P0\n& |2-|"
    doc = PreviewDocument.build(source, tmp_path, 18, 600)
    assert doc.score == parse(without_visibility(source))
    assert doc.part_count == 2 and len(doc.layout.bars) == 1
    assert doc.locate(doc.layout.bars[0], 1)[0] == source.index("|2")
    score, diagnostics = validate(source)
    assert score == doc.score and diagnostics[0].line == 3


def test_visibility_and_zoom_reuse_music_but_reindex_text(tmp_path):
    initial = PreviewDocument.build(DUET, tmp_path, 18, 600)
    book = BarBook(DUET)
    for prefix in ("// @hide 0\n", "// @hide 1\n// @hide 2\n", ""):
        text = prefix + DUET
        doc = PreviewDocument.build(text, tmp_path, 27, 800, previous=initial)
        assert doc.score is initial.score and doc.notation is initial.notation
        book = book.with_visibility(text)
        fresh = BarBook(text)
        assert doc.ranges == book.ranges == fresh.ranges
        assert book.lines == fresh.lines
        assert book.commands[0, 1].span() == fresh.commands[0, 1].span()
        initial = doc
    changed = PreviewDocument.build(DUET.replace("天空", "よう"), tmp_path, 27, 800, previous=initial)
    assert changed.notation is not initial.notation


def test_hidden_longest_part_keeps_beats_and_ragged_bars(tmp_path):
    source = "// @hide 0\n& |1---|2---|\n& |3 4|"
    doc = PreviewDocument.build(source, tmp_path, 18, 600)
    a, b = doc.layout.bars
    assert [t for t, _ in a.beats] == [0, .25, 1]
    assert b.number == 2 and doc.locate(b, 1) is None
    all_hidden = PreviewDocument.build("// @hide 1\n" + source, tmp_path, 18, 600)
    bar = all_hidden.layout.bars[0]
    assert not bar.staff_tops and bar.part_at(bar.top) is None
    assert all_hidden.layout.hit(bar.left + 1, bar.top + 1) is None
    assert bar.playhead(.5) > bar.left


@pytest.mark.parametrize("preview, layout", [(True, "vertical"), (False, "vertical"), (False, "horizontal")])
def test_parallel_lyrics_stack_by_chord_index_without_colliding(glyphs, preview, layout):
    score = parse(r"""\lyrics{雪/風/海/星}{0}{sv:teto}{0}{75}
\lyrics{上/音/声}{0}{sv:gumi}{1}{45}
\lyrics{三/高}{0}{}{2}{60}
\lyrics{次}{1}
& |1/3/5 2 3/5/7 4/6|
& |1---|""")
    renderer.render_to_pil(score, font_size=22, layout=layout, preview=preview)
    for a, b, c in [("雪", "上", "三"), ("海", "音", "高")]:
        assert glyphs[a][3] < glyphs[b][1] and glyphs[b][3] < glyphs[c][1]
        assert glyphs[c][3] < glyphs["次"][1]
        assert abs(glyphs[a][0] - glyphs[c][0]) <= 2
    assert glyphs["上"][1] == pytest.approx(glyphs["声"][1], abs=2)


def test_tiled_render_equals_full_image_across_chord_and_lyric_boundaries():
    score = parse(r"""\lyrics{そ/ら/に}{0}{sv:teto}{0}{60}
\lyrics{は/な}{0}{sv:gumi}{1}{60}
& |1/3 2 3/5-|4---|5---|
& |2/4- 4/6-|1---|3---|""")
    layout = renderer.layout_score_preview(score, 21, 720)
    full = layout.render(0, 0, layout.width, layout.height)
    output = Image.new("RGB", full.size)
    for x in range(0, full.width, 93):
        for y in range(0, full.height, 63):
            output.paste(layout.render(x, y, 93, 63), (x, y))
    assert full.tobytes() == output.tobytes()


def test_large_preview_respects_pixel_budget(monkeypatch, glyphs):
    monkeypatch.setattr(renderer, "_PREVIEW_PIXELS", 60_000)
    score = parse("& |" + "1/3/5 2_ 4_ 3 1|" * 80)
    image = renderer.render_to_pil(score, font_size=36, preview=True, preview_width=640)
    assert image.width * image.height <= renderer._PREVIEW_PIXELS
    assert "…" in glyphs


@pytest.mark.parametrize("layout", ["vertical", "horizontal"])
def test_white_export_preserved(tmp_path, layout):
    score = parse("& |1 2 3 4|")
    image = renderer.render_to_pil(score, layout=layout)
    assert image.getpixel((0, 0)) == (255, 255, 255)
    assert image.getextrema()[0][0] < 50
    path = renderer.render_to_image(score, tmp_path / "score.jpg", layout=layout)
    with Image.open(path) as jpeg:
        assert min(jpeg.getpixel((0, 0))) >= 250

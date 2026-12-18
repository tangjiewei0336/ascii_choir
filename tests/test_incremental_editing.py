"""An incremental edit must always agree with a cold parse and layout."""
from dataclasses import replace

import pytest

from src.core.parser import parse
from src.core.validator import validate
from src.core.lyrics import lyric_lanes
from src.ui.score_preview import PreviewDocument
from src.utils.bar_editor import BarBook
from src.utils.bar_utils import get_bar_ranges_at_cursor, _source_sections


BASE = (
    "\\tonality{C}\n\\bpm{125}\n\\lyrics{あ/い/う/え/お/か/き/く}{0}{sv:teto}{0}{75}\n"
    "\\lyrics{み/む/め}{0}{sv:gumi}{1}{60}\n"
    "& |1/3- 2-|3---|\n& [guitar]|1---|2---|\n\n"
    "& |4/6- 5-|6---|\n& |8|4---|\n\n"
    "\\beat{3/4}\n& |1/3--|2--|\n& |5--|6--|"
)


@pytest.mark.parametrize("before,after", [
    ("1/3- 2-", "1 2 3 4"), ("1/3- 2-", "1/5- ~1/5-"),
    ("あ/い/う", "よ/う/あ"), ("あ/い/う/え/お", "わ/た"),
    ("{sv:teto}{0}{75}", "{sv:gumi}{0}{135}"), ("{sv:gumi}{1}", "{teto}{0}"),
    ("[guitar]|1---|2---|", "[guitar]|1---|3---|"), ("[guitar]", "[drums]"),
    ("\\tonality{C}", "\\tonality{D}"), ("\\bpm{125}", "\\bpm{90}"),
    ("\\beat{3/4}", "\\beat{3/8}"), ("& |4/6-", "\\tonality{-5}\n& |4/6-"),
    ("& |8|4---|", "& |2---|4---|\n& |3---|4---|"),
    ("& |4/6- 5-|6---|\n& |8|4---|\n\n", ""),
    ("\\tonality{C}", "// @track 1 节奏吉他\n\\tonality{C}"),
])
def test_preview_and_validation_agree_after_semantic_changes(tmp_path, before, after):
    old = PreviewDocument.build(BASE, tmp_path, 22, 720)
    source = BASE.replace(before, after)
    assert BASE != source
    updated = PreviewDocument.build(source, tmp_path, 22, 720, previous=old)
    cold = PreviewDocument.build(source, tmp_path, 22, 720)
    assert updated.score == cold.score
    assert updated.notation.lanes == cold.notation.lanes
    assert updated.notation.assigned == cold.notation.assigned
    assert updated.ranges == cold.ranges
    assert updated.layout.bars == cold.layout.bars
    w, h = cold.layout.width, cold.layout.height
    assert updated.layout.render(0, 0, w, h).tobytes() == cold.layout.render(0, 0, w, h).tobytes()
    assert validate(source, previous=old.score) == validate(source)
    assert old.score == parse(BASE) and old.notation.lanes == lyric_lanes(old.score)


def test_book_uses_unchanged_parts_and_invalidates_repeats():
    book = BarBook(BASE)
    first = book.score.sections[0][0]
    phrase, harmony = book.phrases(1, 0)
    new = book.write_lyrics(1, 0, [replace(phrase, words=("ち", "し")), harmony])
    assert new.score.sections[0][0] is first
    assert new.lanes[0, 1, 0] is book.lanes[0, 1, 0]
    assert new.lanes == lyric_lanes(new.score)
    assert new.source != book.source
    updated = new.write(2, 1, "7---", new.cell(2, 1).words, "")
    assert updated.score.sections[1][1].bars[0].events[0].midi == 71
    assert updated.score == parse(updated.source)


def test_definition_changes_invalidate_expanded_part():
    src = "\\define{test}{1 2 3 4}\n& |[test]|\n& |3---|"
    previous = parse(src)
    changed = src.replace("1 2 3 4", "2 3 4 5")
    warm = parse(changed, previous=previous)
    assert warm == parse(changed)
    assert warm.sections[0][0] is not previous.sections[0][0]
    assert warm.sections[0][1] is previous.sections[0][1]


def test_source_ranges_stay_absolute_with_multiline_scopes_and_long_comments():
    padding = "// " + ("前文" * 2200) + "\n\n"
    for content in ("& |1---|2---|\n& |3---|4---|", "& [8va](|1---|\n\n|2---|)\n& |3---|4---|"):
        source = padding + content + "\n\n& |0---|"
        parts = _source_sections(source)[0]
        start = source.index("|2")
        current, together = get_bar_ranges_at_cursor(source, start)
        assert current == [(start, parts[0].pipes[2])]
        assert together == [(p.pipes[1], p.pipes[2]) for p in parts]


def test_long_diagnostics_preserve_comment_and_token_offsets():
    text = ("// 注释 [ignored] 全角 ９\n& [guitar] |1 2 3 4|\n\n" * 115
            + "    &  | 9 2 3 4 |    //  trailing\n& |[unknown_tag] １ 2 3 4|")
    _, issues = validate(text)
    bad = next(i for i in issues if "无法识别的音符" in i.message)
    assert text[bad.start_pos:bad.end_pos] == "9"
    assert bad.column == 10
    assert any(text[i.start_pos:i.end_pos] == "[unknown_tag]" for i in issues)
    assert [text[i.start_pos:i.end_pos] for i in issues if i.message.startswith("全角")] == ["１"]

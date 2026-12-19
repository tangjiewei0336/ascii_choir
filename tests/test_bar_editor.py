"""Editing uses written lyric indices, even when several parts sound at the same time."""
from pathlib import Path

import pytest

from src.core.parser import parse
from src.core.scheduler import schedule_segments
from src.utils.bar_editor import BarBook
from src.utils.bar_utils import score_ranges
from src.ui.score_preview import PreviewDocument
from src.voice.lyrics_synth import collect_synthv_tracks


def test_new_score_create_two_singers_and_insert_in_three_beats():
    book = BarBook("\\beat{3/4}\n\\bpm{136}\n").add_track("sv:teto")
    book = book.write(1, 0, "1 2 3", ["あ", "", "お"], "sv:teto")
    book = book.insert_bar(1).add_track("guitar_electric").add_track("sv:gumi")
    assert book.cell(2, 1).melody == "0--"
    updated = book.write(2, 2, "3 4 1", ["た", "つ", "お"], "sv:gumi")
    assert r"\lyrics{あ/_/お}{0}{sv:teto}" in updated.source
    assert [len(p.bars) for p in updated.score.parts] == [2] * 3
    tracks = collect_synthv_tracks(updated.score, schedule_segments(updated.score))
    assert [tr.voice for tr in tracks] == ["sv:teto", "sv:gumi"]
    assert [n[3] for n in tracks[0].notes if n[2] is not None] == ["あ", "お"]
    assert tracks[0].notes[-1][0] == pytest.approx(120 / 136, abs=1/44100)
    first_gumi = next(n for n in tracks[1].notes if n[2] is not None)
    assert first_gumi[0] == pytest.approx(180 / 136, abs=1/44100)


def test_add_track_pads_shorter_sections_preserving_comments_and_tts():
    src = "// pre\n\\beat{3/4}\n|1--| // keep\n\n\\tts{words}{en}\n\n\\beat{4/4}\n& |1---|2---|\n& |5---|"
    book = BarBook(src).add_track("sv:gumi")
    assert "& |1--| // keep" in book.source and "\\tts{words}{en}" in book.source
    assert [len(s) for s in book.score.sections] == [3, 3]
    assert [book.cell(i, 2).melody for i in (1, 2, 3)] == ["0--", "0---", "0---"]
    inserted = book.insert_bar(3)
    assert len(inserted.bars) == 4 and inserted.cell(4, 1).melody == "0---"
    assert inserted.cell(3, 1).melody == "0---"


def test_cell_write_preserves_unrelated_bytes_and_next_bar_alignment():
    src = r"""// \lyrics{example}{0}
\lyrics{あ/い/う/え/お}{0}{sv:teto}{0}{93}
\lyrics{は/な}{1}{sv:gumi}
& |1 ~1 2- |3 4 5- | // keep
& [pp]|1---|2---|
"""
    book = BarBook(src)
    assert book.cell(1, 0).words == ("あ", "い")
    assert book.cell(2, 1).words == ("な",)
    updated = book.write(1, 0, "1 2 3-", ["お", "う", "え"], "sv:teto")
    assert updated.source == src.replace("あ/い", "お/う/え").replace("1 ~1 2-", "1 2 3-")
    assert updated.cell(2, 0).words == ("う", "え", "お")
    assert updated.write(1, 0, "1 2 3-", ["お", "う", "え"], "sv:teto") is updated


def test_lyrics_carry_to_next_section_inline_notes_and_later_reset():
    src = "\\lyrics{あ/い/う/え}{0}{sv:teto}\n& |1 ~1 2(に) 3|\n\n& |4---|\n\n\\lyrics{お}{0}{sv:gumi}\n& |5---|"
    book = BarBook(src)
    assert book.cell(1, 0).words == ("あ", "い")
    assert book.cell(2, 0).words == ("う",)
    assert book.cell(3, 0).words == ("お",)
    assert book.write(2, 0, "4---", ["は"], "sv:teto").source == src.replace("う", "は")


def test_multiple_voices_tied_dashes_and_missing_slots():
    src = "\\lyrics{あ/-/い}{0}{sv:teto}\n\\lyrics{う}{0}{sv:gumi}\n& |1 ~1 2 3|4---|"
    book = BarBook(src)
    assert book.cell(1, 0).words == ("あ", "い", "う")
    updated = book.write(1, 0, "1 ~1 2 3", ["う", "あ", "い"], "sv:teto")
    assert r"\lyrics{う/-/あ}{0}{sv:teto}" in updated.source
    assert r"\lyrics{い}{0}{sv:gumi}" in updated.source
    assert updated.write(2, 0, "4---", ["お"], "sv:gumi").cell(1, 0).words == ("う", "あ", "い")
    blank = BarBook("& |1- 2-|3- 4-|").write(2, 0, "3- 4-", ["あ", "い"], "sv:teto")
    assert blank.cell(1, 0).words == ("", "") and "_/_/あ/い" in blank.source


def test_empty_voice_is_silent_and_bad_edits_cannot_replace_source():
    from src.voice.lyrics_synth import VocalPlan

    src = "\\lyrics{}{0}{sv:teto}\n& |1---|"
    book = BarBook(src)
    plan = VocalPlan(book.score, schedule_segments(book.score), 44100)
    assert not plan.synthv_tracks() and plan.sections()[0].parts == {0}
    with pytest.raises(ValueError):
        book.write(1, 0, "1---|2---", ["あ"], "sv:teto")
    with pytest.raises(ValueError):
        book.write(1, 0, "1---", ["あ/い"], "sv:teto")
    assert book.source == src


def test_repeats_use_same_written_bar_with_separate_lyrics():
    source = "\\lyrics{あ/い/う/え/お}{0}{sv:teto}\n& |:1---|2---:|3---|"
    book = BarBook(source)
    assert book.cell(3, 0).melody == "1---" and book.cell(3, 0).words == ("う",)
    updated = book.write(3, 0, "4---", ["な"], "sv:teto")
    assert "|:4---|2---:|3---|" in updated.source
    assert updated.cell(1, 0).words == ("あ",) and updated.cell(3, 0).words == ("な",)


def test_implicit_barlines_and_import_navigation(tmp_path):
    source = "\\lyrics{a/b}\n1---|2---"
    score = parse(source)
    spans = score_ranges(score, source)
    assert [source[a:b] for a, b in spans.values()] == ["1---", "|2---"]
    (tmp_path / "verse.choir").write_text("& |1---|1---|", encoding="utf8")
    source = "\\import{verse.choir}\n\n& |3---|"
    preview = PreviewDocument.build(source, tmp_path, 18, 600)
    assert preview.locate(preview.layout.bars[1], 0) == (0, source.index("\n"))
    assert preview.locate(preview.layout.bars[2], 0)[0] == source.index("|3")


def test_full_arrangement_roundtrip_and_last_drum_housekeeping():
    path = Path(__file__).resolve().parents[1] / "workspaces" / "示例" / "Kizuna Music - Teto + GUMI.choir"
    book = BarBook(path.read_text(encoding="utf8"))
    assert len(book.bars) == 241
    assert len(book.ranges) == 2410
    assert all(len(s) == 10 for s in book.score.sections)
    assert all(abs(sum(ev.duration_beats for ev in b.events) - 4) < 1e-6
               for part in book.score.parts for b in part.bars)
    segments = schedule_segments(book.score)
    assert sum(s.duration for s in segments) == pytest.approx(241 * 240 / 189)
    assert [sum(n[2] is not None for n in tr.notes) for tr in collect_synthv_tracks(book.score, segments)] == [
        623, 385, 12, 15,  # the last same-pitch o + u is now one sustained vowel
    ]
    assert book.cell(9, 0).words == ("し", "つ", "の", "ま", "ど")
    assert book.cell(241, 9).pitches == ("F2", "F2", "F2", "C2")
    assert book.insert_bar(238).cell(239, 4).melody == "0---"

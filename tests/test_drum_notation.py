"""Percussion uses the same MIDI positions, durations and symbols in every output."""
from copy import deepcopy

from PIL import ImageChops
import pytest

from src.core.parser import parse
from src.instruments.instrument_dialog import DRUM_MAP
from src.instruments.instrument_registry import midi_to_simplified_notation
from src.ui.score_preview import PreviewDocument
from src.utils import drum_notation as drums, renderer
from src.utils.score_print import make_plan


SOURCE = """& [drums]|..1/..#4_ ..#4_ ..2/..#4_ ..#4_ ..1/..#6_ ..#4_ ..2/..#4_ ..#4_|..1/.#1- ..2/.6-|
& |1 2 3 4|5 6 7 1.|"""
KEYS = {36, 38, 42, 46, 49, 57}


def test_every_bundled_drum_has_a_distinct_glyph_in_both_themes():
    assert set(drums.KIT) == {m for m, _, _ in DRUM_MAP}
    assert len({(key.step, key.shape) for key in drums.KIT.values()}) == len(drums.KIT)
    for paper in (False, True):
        glyphs = {drums.legend_symbol(m, 7, paper=paper).tobytes() for m in drums.KIT}
        assert len(glyphs) == len(drums.KIT)
    assert drums.ordered([42, 61, 36, 42]) == [36, 42, 61]
    assert drums.key(61).short == "BL"
    assert drums.label(82) == "MIDI 82"
    for midi in drums.KIT:
        token = midi_to_simplified_notation(midi)
        drum = parse(f"& [drums]|{token}---|")
        assert drum.sections[0][0].bars[0].events[0].midi == midi


@pytest.mark.parametrize("mode", ["continuous", "thumbnail", "paper", "vertical", "horizontal"])
def test_every_output_uses_real_hits_instead_of_melodic_notes(monkeypatch, mode):
    score = parse("\\tonality{3}\n" + SOURCE)
    unchanged = deepcopy(score)
    notation = renderer.PreviewNotation(score)
    assert notation.drum_keys == {0: KEYS}
    calls, legends = [], []
    paste, strip = drums.paste_bar, drums.legend_strip

    def record(image, x, cy, width, size, hits, **kwargs):
        calls.append((hits, kwargs["paper"]))
        paste(image, x, cy, width, size, hits, **kwargs)

    def key(notes, *args):
        legends.append(set(notes))
        return strip(notes, *args)

    monkeypatch.setattr(drums, "paste_bar", record)
    monkeypatch.setattr(drums, "legend_strip", key)
    if mode == "paper":
        plan = make_plan(notation, "Drums")
        assert set(plan.drum_keys) == KEYS
        plan.render(0)
    elif mode == "continuous":
        layout = notation.layout(25, 320)
        layout.render(0, 0, layout.width, layout.height)
    else:
        renderer.render_to_pil(score, layout=mode, preview=mode == "thumbnail")
    paper = mode not in ("continuous", "thumbnail")
    assert legends == ([KEYS] if paper else [])
    assert [p for _, p in calls] == [paper, paper]
    hits, tail = [row for row, _ in calls]
    assert [h.tick for h in hits] == [i/2 for i in range(8)]
    assert all(h.duration == .5 for h in hits)
    assert [h.midis for h in hits] == [
        (36, 42), (42,), (38, 42), (42,), (36, 46), (42,), (38, 42), (42,)]
    assert [(h.midis, h.duration) for h in tail] == [((36, 49), 2), ((38, 57), 2)]
    assert score == unchanged


def test_kit_tiling_and_hit_testing_are_independent_of_zoom(tmp_path):
    for size in (12, 29, 52):
        doc = PreviewDocument.build("// @track 0 Drum kit\n" + SOURCE, tmp_path, size, 360)
        layout = doc.layout
        a, b = layout.bars
        assert layout.at_x(b.left) == b
        assert layout.hit(b.left, b.staff_tops[0]+5) == b
        assert doc.source[doc.locate(b, 0)[0]:].startswith("|..1/.#1")
        assert a.playhead(.5) == dict(a.beats)[.5]
        assert layout.frozen_width == a.left
        full = layout.render(0, 0, layout.width, layout.height)
        # Cut through the frozen clef, a barline, a cymbal and the five rules.
        for x, y, w, h in [(0, 0, a.left, layout.height), (a.left//2, 0, a.left, layout.height),
                           (b.left-11, 10, 92, b.bottom-10),
                           (a.playhead(.5), a.staff_tops[0]+13, 97, 81)]:
            tile = layout.render(x, y, w, h)
            assert ImageChops.difference(full.crop((x, y, x+w, y+h)), tile).getbbox() is None


def test_switching_instruments_and_hiding_a_track_invalidates_only_its_notation(tmp_path):
    source = "& [drums]|..1---|\n& |1---|"
    drum = PreviewDocument.build(source, tmp_path, 23, 720)
    hidden = PreviewDocument.build("// @hide 0\n" + source, tmp_path, 23, 720, previous=drum)
    assert hidden.notation is drum.notation
    assert hidden.layout.bars[0].part_indices == (1,)
    assert not make_plan(hidden.notation, "x", hidden=hidden.hidden).drum_keys
    assert make_plan(hidden.notation, "x").drum_keys == (36,)
    guitar = PreviewDocument.build(source.replace("drums", "guitar"), tmp_path, 23, 720, previous=drum)
    assert guitar.layout.frozen_width < drum.layout.frozen_width
    assert not guitar.notation.drum_keys
    assert guitar.layout.measure_cache[1][1].parts[0][0].pitches
    mixed = PreviewDocument.build(source + "\n\n& [guitar]|..1---|", tmp_path, 23, 720, previous=drum)
    assert mixed.layout.measure_cache[1][1].parts[0][0].drum_hit == (36,)
    assert mixed.layout.measure_cache[2][1].parts[0][0].drum_hit is None


def test_compound_lengths_keep_every_half_beat_without_a_second_attack():
    score = parse("& [drums]|0----_ ..1__ ..1__ ..2|..2----_ ..1__ ..1__ ..2|")
    doc = renderer.PreviewNotation(score)
    a, b = doc.layout(24, 500).bars
    assert [f*4 for f, _ in a.beats] == [0, 1, 2, 2.5, 2.75, 3, 4]
    assert a.right-a.left == b.right-b.left
    rest, snare = doc.assigned[0][0]
    assert [v[2] for v in rest] == [2, .5, .25, .25, 1]
    assert not any(v[4] for v in rest)
    assert snare[0][3] and snare[1][4] and snare[1][6] == [38]
    assert len(score.sections[0][0].bars[1].events) == 4
    assert score.sections[0][0].bars[1].events[0].duration_beats == 2.5
    for duration in (4, 3.5, 1.5, .75, .375, 1/3):
        assert drums.durations(duration) == (duration,)


def test_beams_break_at_beats_rests_and_tuplets():
    hits = [drums.Hit(i*30, tick, length, midis) for i, (tick, length, midis) in enumerate([
        (0, .5, (36,)), (.5, .5, (42,)), (1, .25, (38,)), (1.25, .25, ()),
        (1.5, .5, (46,)), (2, 1/3, (49,)), (2+1/3, 1/3, (42,)), (2+2/3, 1/3, (42,))])]
    assert [len(g) for g in drums._groups(hits)] == [2, 1, 1, 1, 3]
    assert drums._rhythm(.75) == (1, 1, False, .5)
    assert drums._rhythm(1/3) == (1, 0, True, .5)


def test_sustained_cymbal_looks_different_even_without_a_kick_on_the_same_stem():
    for midi in (42, 46, 49, 57):
        for paper in (False, True):
            short, long = (drums._bar(90, 27, [drums.Hit(30, 0, d, (midi,))], paper, True)
                           for d in (1, 2))
            assert ImageChops.difference(short, long).getbbox()

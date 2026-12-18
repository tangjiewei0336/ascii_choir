"""Numbered notation duration, repetition and selective chord ties."""
from src.core.parser import parse
from src.core.scheduler import schedule


def _notes(source):
    return [(n.start_time, n.duration, n.midis) for n in schedule(parse(source))]


def test_shared_duration_and_partial_ties():
    assert _notes("& |1/3/5__ ~1/3/5--_|") == [(0, .875, [60, 64, 67])]
    assert _notes("& |1 ~1/3 ~1/3/5 ~5|") == [(0, 1.5, [60]), (.5, 1, [64]), (1, 1, [67])]
    assert _notes("& |1/3 0 ~1/3 4|") == [
        (0, .5, [60, 64]), (1, .5, [60, 64]), (1.5, .5, [65]),
    ]


def test_repeat_is_not_a_reference_to_the_previous_chord():
    score = parse("& |1/3---|8|~1/3 2--|")
    first, repeated, last = score.parts[0].bars
    assert first is not repeated
    assert first.events[0].midis is not repeated.events[0].midis
    assert not first.events[0].tied_to_next and repeated.events[0].tied_to_next
    assert last.events[0].tied_from_prev_midis == [60, 64]
    assert [n.duration for n in schedule(score)] == [2, 2.5, 1.5]
    assert [m[0] for _, _, m in _notes("& |:1---|2---:|3---|")] == [60, 62, 60, 62, 64]


def test_inherited_percussion_mapping_ignores_song_key():
    notes = schedule(parse("\\tonality{D}\n& [drums]|1/2---|\n\n& |3/4---|"))
    assert [(n.midis, n.instrument) for n in notes] == [([60, 62], "drums"), ([64, 65], "drums")]

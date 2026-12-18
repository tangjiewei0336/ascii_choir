"""Chord lyrics use the same pitch, timing and consumption rules in all views."""
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from src.core.parser import parse
from src.core.scheduler import schedule_segments
from src.utils.bar_editor import BarBook
from src.voice import lyrics_synth, synthv, teto_synth
from src.voice.synthv_project import make_project, score_tracks


CHORDS = r"""\lyrics{あ/き/う/え/お}{0}{sv:teto}{0}{84}
\lyrics{ま/み/む/め}{0}{sv:gumi}{1}{61}
\lyrics{た/ち}{0}{sv:teto}{2}{42}
& |1/3/5 2 3/5/7 4/6|1/3---|"""


def _sounding(track):
    return [n for n in track.notes if n[2] is not None]


@pytest.mark.parametrize("voice", ["sv:teto", "sv:gumi", "teto", "42"])
def test_yo_long_preserves_slots_and_music_for_all_singers(voice):
    source = rf"""\lyrics{{よう/よ/う/だ/きょ/う/は/う}}{{0}}{{{voice}}}{{0}}{{81}}
& |1 2 2 3|4 5 6 7|"""
    book = BarBook(source)
    track, = next(lyrics_synth.iter_voice_tracks(book.score, schedule_segments(book.score)))
    assert _sounding(track) == [
        (0, .5, 60, "よ", 81), (.5, 1, 62, "よ", 81), (1.5, .5, 64, "だ", 81),
        (2, .5, 65, "きょ", 81), (2.5, .5, 67, "お", 81),
        (3, .5, 69, "は", 81), (3.5, .5, 71, "う", 81),
    ]
    assert book.cell(1, 0).words == ("よう", "よ", "う", "だ")
    assert book.phrases(2, 0)[0].words == ("きょ", "う", "は", "う")
    assert book.source == source


def test_yo_long_katakana_inline_and_chord_lanes():
    source = r"""\lyrics{ヨ/ウ/う}{0}{sv:teto}
\lyrics{う/あ/う/ヨウ}{0}{sv:teto}{1}{48}
& |1/3(よう) 1/3 1/3 1/3|"""
    a, b = score_tracks(source, None)
    assert [n[3] for n in _sounding(a)] == ["よ", "ヨ", "う"]
    assert [n[3] for n in _sounding(b)] == ["う", "あ", "う", "ヨ"]
    assert lyrics_synth._normalize_lyric_for_voicevox("しょう") == "ショ"
    assert lyrics_synth._normalize_lyric_for_voicevox("ﾖｳ") == "ヨ"
    assert teto_synth._kana("ヨウ") == "よ"
    assert teto_synth.vowel("よう") == "お"
    assert teto_synth._kana("う") == "う"


def test_yo_long_never_crosses_rest_narration_singer_or_gain_boundary():
    for notes in ("1 0 1-", "1 1 1-"):
        words = "よ/う" if "0" in notes else "よ/_/う"
        track, = score_tracks(rf"\lyrics{{{words}}}{{0}}{{sv:teto}}" + "\n& |" + notes + "|", None)
        assert [n[3] for n in _sounding(track)] == ["よ", "う"]
    source = "\\lyrics{よ/う}{0}{sv:teto}\n& |1---|"
    assert _sounding(score_tracks(source + "1---|", None)[0]) == [(0, 4, 60, "よ", 60)]
    assert _sounding(score_tracks(source + "\n\n& |1---|", None)[0]) == [(0, 4, 60, "よ", 60)]
    explicit = source.replace("よ/う", "よ/お") + "\n\n& |1---|"
    assert [n[3] for n in _sounding(score_tracks(explicit, None)[0])] == ["よ", "お"]
    assert _sounding(score_tracks(source + "\n\n& |2---|", None)[0])[-1] == (2, 2, 62, "お", 60)
    narrated = source + "\n\n\\tts{休み}{ja}\n\n& |2---|"
    assert _sounding(score_tracks(narrated, None)[0])[-1][3] == "う"
    src = "\\lyrics{よ}{0}{sv:teto}{0}{44}\n\\lyrics{う}{0}{sv:teto}{0}{99}\n& |1- 1-|"
    assert _sounding(score_tracks(src, None)[0])[-1] == (1, 1, 60, "お", 99)
    duet = src.replace("{sv:teto}{0}{99}", "{sv:gumi}{0}{99}")
    assert _sounding(score_tracks(duet, None)[1])[-1] == (1, 1, 60, "う", 99)


def test_three_chord_lines_and_two_independent_teto_tracks():
    tracks = score_tracks(CHORDS, None)
    assert [(t.part, t.voice, t.melody) for t in tracks] == [
        (0, "sv:teto", 0), (0, "sv:gumi", 1), (0, "sv:teto", 2),
    ]
    assert _sounding(tracks[1]) == [
        (0, .5, 64, "ま", 61), (1, .5, 67, "み", 61), (1.5, .5, 69, "む", 61), (2, 2, 64, "め", 61)
    ]
    assert _sounding(tracks[2]) == [(0, .5, 67, "た", 42), (1, .5, 71, "ち", 42)]
    project = make_project(tracks)
    assert len({t["name"] for t in project["tracks"]}) == 3
    assert [t["mainGroup"]["notes"][0]["onset"] for t in project["tracks"]] == [0, 0, 0]
    assert [len(t["mainGroup"]["notes"]) for t in project["tracks"]] == [5, 4, 2]


def test_same_singer_can_be_mixed_twice_on_one_part_without_retriggering_piano(monkeypatch):
    score = parse(CHORDS)
    plan = lyrics_synth.VocalPlan(score, schedule_segments(score), 8000)
    assert plan.sections()[0].parts == {0}
    monkeypatch.setattr(lyrics_synth, "get_cached_audio", lambda k: None)
    monkeypatch.setattr(lyrics_synth, "voice_cache_version", lambda v: "")
    monkeypatch.setattr(lyrics_synth, "save_audio_to_cache", lambda *args: None)

    def synthetic(tracks, rate, **kwargs):
        stems = []
        for tr in tracks:
            stem = np.zeros(4*rate, dtype=np.float32)
            for start, duration, *_ in _sounding(tr):
                stem[round(start*rate):round((start+duration)*rate)] = .1
            stems.append(stem)
        return stems

    monkeypatch.setattr(synthv, "synthesize_tracks", synthetic)
    audio, duration = lyrics_synth.render_vocals(plan.synthv_tracks(), 8000)
    assert duration == 4
    assert audio[2000] == pytest.approx(.187)
    assert audio[6000] == pytest.approx(.084)
    assert audio[10000] == pytest.approx(.187)
    assert audio[18000] == pytest.approx(.145)


def test_carry_is_per_tone_and_tts_is_not_a_note():
    src = r"""\lyrics{あ}{0}{sv:teto}{0}{41}
\lyrics{き/く}{0}{sv:gumi}{1}{87}
& |1/3---|

\tts{A}{ja}

\lyrics{う/え}{0}{sv:teto}{0}{60}
& |4- 3/5-|"""
    book = BarBook(src)
    first, upper = book.phrases(2, 0)
    assert first.words == ("う", "え") and upper.words == ("く",)
    updated = book.write_lyrics(2, 0, (first, replace(upper, words=("か",), volume=110)))
    assert updated.source == src.replace("き/く", "き/か").replace("{87}", "{110}")
    assert _sounding(score_tracks(updated.source, None)[1])[-1] == (3, 1, 67, "か", 110)


def test_untouched_chord_rows_keep_shorthand_comments_and_display_only():
    src = r"""// \lyrics{example}
\lyrics{あ/い}{0}{sv:teto}  // first phrase
\lyrics{う/え}{0}{sv:gumi}{0}{119}
& |1/3/5 2 3/5/7 4/6|"""
    book = BarBook(src)
    first, second, upper, third = book.phrases(1, 0)
    assert first.volume == 60 and second.volume == 119
    updated = book.write_lyrics(1, 0, [
        first, replace(second, volume=0), replace(upper, words=("の", "", "よ"), voice="42", volume=150),
        replace(third, words=("た", "と")),
    ])
    assert updated.source.startswith(src.split("{119}")[0] + "{0}")
    assert "\\lyrics{の/_/よ}{0}{42}{1}{150}\n\\lyrics{た/と}{0}{}{2}{60}" in updated.source
    assert updated.write_lyrics(1, 0, updated.phrases(1, 0)) is updated
    tracks = next(lyrics_synth.iter_voice_tracks(updated.score, schedule_segments(updated.score)))
    assert [t.voice for t in tracks] == ["sv:teto", "sv:gumi", 42]
    assert [n[3] for n in _sounding(tracks[-1])] == ["の", "よ"]


@pytest.mark.parametrize("changes", [
    {"voice": "sv:bad"}, {"voice": "42}{0"}, {"volume": 151}, {"volume": -1},
    {"melody": 1}, {"part": 1}, {"words": ("too/many", "x")},
])
def test_bad_parameters_and_stale_pitch_cannot_partially_modify_a_score(changes):
    book = BarBook(CHORDS)
    first, second, third = book.phrases(1, 0)
    with pytest.raises(ValueError):
        book.write_lyrics(1, 0, (replace(first, volume=13), second, replace(third, **changes)))
    assert book.source == CHORDS


def test_held_tone_unvoiced_slot_inline_text_and_independent_new_attack():
    source = r"""\lyrics{_/い}{0}{sv:teto}
\lyrics{や/ゆ/よ/さ}{0}{sv:gumi}{1}{97}
& |1/3 ~1/4 2/5(お) 3/6|"""
    book = BarBook(source)
    first, second = book.phrases(1, 0)
    assert first.words == ("", "い") and first.events == (0, 3)
    assert second.words == ("や", "ゆ", "よ", "さ")
    tracks = score_tracks(source, None)
    assert [n[3] for n in _sounding(tracks[0])] == ["お", "い"]
    assert [n[0] for n in _sounding(tracks[1])] == [0, .5, 1, 1.5]


@pytest.mark.parametrize("dash", ["", "-/"])
def test_breaking_a_tie_does_not_move_either_lyric_row(dash):
    book = BarBook(
        f"\\lyrics{{あ/{dash}い}}{{0}}{{sv:teto}}\n\\lyrics{{き/{dash}く}}{{0}}{{sv:gumi}}{{1}}{{55}}\n"
        "& |1/3---|~1/3 2/4--|"
    )
    inserted = book.insert_bar(1)
    assert [r.words for r in inserted.phrases(3, 0)] == [("", "い"), ("", "く")]
    changed = book.write(1, 0, "1/6---", ["た"], "sv:teto")
    assert [r.words for r in changed.phrases(2, 0)] == [("い",), ("", "く")]
    restored = changed.write(1, 0, "1/3---", ["た"], "sv:teto")
    assert [r.words for r in restored.phrases(2, 0)] == [("い",), ("く",)]


def test_adding_and_removing_a_harmony_slot_preserves_following_words():
    source = r"""\lyrics{ま/む}{0}{sv:gumi}{1}{80}
& |1/3 2--|3/5---|"""
    book = BarBook(source)
    changed = book.write(1, 0, "1/3 2/4--", ["", ""], "")
    assert changed.source == source.replace("ま/む", "ま/_/む").replace(" 2--", " 2/4--")
    assert changed.write(1, 0, "1/3 2--", ["", ""], "").source == source
    with pytest.raises(ValueError):
        book.write(1, 0, "1 2--", ["", ""], "")


def test_gain_only_preserves_voice_macro_spaces_and_unfilled_tail():
    src = r"""\define{lead}{sv:teto}
\lyrics{ あ / い }{0}{[lead]}{0}{80} // keep
& |1 2 3 4|"""
    book = BarBook(src)
    phrase, = book.phrases(1, 0)
    assert book.write_lyrics(1, 0, [replace(phrase, volume=73)]).source == src.replace("{80}", "{73}")


def test_chord_example_round_trip_and_live_slot_times():
    from src.core.validator import validate
    from src.voice.synthv_live import _request
    src = (Path(__file__).resolve().parents[1] / "workspaces/示例/和弦配词.choir").read_text(encoding="utf8")
    assert not validate(src)[1]
    book = BarBook(src)
    for i in range(1, 5):
        assert book.write_lyrics(i, 0, book.phrases(i, 0)) is book
    tracks = score_tracks(src, None)
    assert [len(_sounding(tr)) for tr in tracks] == [11, 9, 7]
    for wav in (True, False):
        notes = [line.split("\t") for line in _request("check", tracks, 8, wav=wav).splitlines()[1:-1]]
        onsets = [note for note in notes if note[1] == notes[0][1]]
        assert len({note[0] for note in onsets}) == 3
        assert [int(note[3]) for note in onsets] == [60, 64, 67]
        assert all((note[4] == "0") == wav for note in onsets)

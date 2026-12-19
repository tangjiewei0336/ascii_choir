import numpy as np
import pytest

from src.core.parser import parse
from src.voice import synthv
from src.voice.synthv_project import score_tracks
from src.voice.vocal_check import check_part, check_take


R = 44100


def sine(freq, length=.32, level=.1):
    t = np.arange(round(length*R)) / R
    return (level * np.sin(2*np.pi*freq*t)).astype('f')


def test_check_tells_harmonics_from_octave_errors_and_ignores_noise():
    base = sine(493.88, level=.009) + sine(987.76, level=.1)
    audio = np.hstack([base, sine(987.76), sine(440), sine(0), sine(493.88),
                       np.random.default_rng(11).standard_normal(len(base)) * .03])
    notes = [(i*.32, .32, 71, word, 0 if i == 4 else 100) for i, word in enumerate("だかたむこさ")]
    check = check_take(audio, R, notes)
    assert check.total == 5 and check.voiced == 3
    assert [flag.word for flag in check.flagged] == ["か", "た", "む"]
    assert check.flagged[0].cents == pytest.approx(1200, abs=2)
    assert check.flagged[1].cents == pytest.approx(-200, abs=2)
    assert check.flagged[2].cents is None


def test_check_excludes_stops_short_notes_and_can_cancel():
    audio = sine(0)
    notes = [(0, .5, None, "", 60), (.5, .18, 60, "っ", 60), (.68, .06, 60, "あ", 60)]
    assert not check_take(audio, R, notes).flagged
    with pytest.raises(InterruptedError):
        check_take(audio, R, notes, lambda: True)
    with pytest.raises(ValueError):
        check_take(np.array([np.nan]), R, notes)


def test_checks_match_the_correct_part_and_music_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path)
    source = "\\lyrics{そ/ら}{0}{sv:teto}\n& |6---|\n\n\\tts{read}{ja}\n\n& |6---|"
    score = parse(source)
    with pytest.raises(ValueError):
        check_part(score, 0)
    np.savez(synthv._stem_file(score_tracks(source, None)), np.hstack([sine(440, 2), sine(0, 2)]))
    [(track, stats, bars)] = check_part(score, 0)
    assert track.part == 0 and bars == [2]
    assert stats.median_abs_cents < 1. and stats.flagged[0].word == "ら"

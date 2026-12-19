"""Verify actual singer and bar boundaries without using the user's audio devices."""
from unittest.mock import Mock

import numpy as np
import pytest

from src.audio import audition
from src.audio.player import Player
from src.core.parser import parse
from src.core.scheduler import schedule_segments
from src.voice import synthv, synthv_live
from src.voice.lyrics_synth import VocalPlan, _apply_gain_envelope


R = 44100
SCORE = (
    "// @mixer classic\n"  # exact dry-mono gain/crop regression
    "\\bpm{120}\n\\lyrics{た/ち/つ}{0}{sv:teto}{0}{100}\n"
    "\\lyrics{さ/し/す}{1}{sv:gumi}{0}{50}\n"
    "& |1---|2---|3---|\n& |3---|4---|5---|"
)


@pytest.fixture
def player(monkeypatch, tmp_path):
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path)
    monkeypatch.setattr(synthv_live, "connected", lambda: True)
    p = Player(str(tmp_path))
    p._render_notes = Mock(side_effect=AssertionError("unexpected instrument fallback"))
    return p


def install(score):
    plan = VocalPlan(score, schedule_segments(score), R)
    path = synthv._stem_file(plan.synthv_tracks())
    wave = np.repeat(np.array([.1, .2, .3], np.float32), R * 2)
    np.savez(path, wave, wave[::-1] * 2)
    return wave


def test_solo_real_stem_gain_changes_and_adjacent_ensemble(player):
    score = parse(SCORE)
    wave = install(score)
    solo = audition.render_measure(player, score, (0, 1), 0)
    assert solo.lead == 0 and solo.length == 2.0 and not solo.live
    assert len(solo.audio) == R * 2 and solo.audio[0] == solo.audio[-1] == 0
    np.testing.assert_array_equal(solo.audio[200:-200], wave[2*R+200:4*R-200])
    changed = parse(SCORE.replace("{100}", "{25}"))
    quieter = audition.render_measure(player, changed, (0, 1), 0)
    np.testing.assert_allclose(quieter.audio, solo.audio * .25)
    both = audition.render_measure(player, score, (0, 1), None, True)
    assert len(both.audio) == 6 * R and both.lead == 2
    np.testing.assert_allclose(both.audio[200:-200], .4)
    assert len(audition.render_measure(player, score, (0, 0), 1, True).audio) == 4 * R


def test_gain_for_excerpt_matches_full_mix_even_in_silent_gaps():
    notes = [(1., .5, 50, "a", 25), (2., 2., 52, "b", 0), (5., .25, 55, "c", 150)]
    samples = np.ones(600, np.float32)
    full = _apply_gain_envelope(samples, 100, notes, include_tails=True)
    for start in (0, 150, 200, 418, 510):
        clip = samples[start:start + 120]
        adjusted = _apply_gain_envelope(clip, 100, notes, include_tails=True, offset_samples=start)
        np.testing.assert_array_equal(adjusted, full[start:start + 120])


def test_modified_lyrics_use_live_draft_not_old_stem(player):
    install(parse(SCORE))
    draft = parse(SCORE.replace("ち", "み"))
    result = audition.render_measure(player, draft, (0, 1), 0)
    assert not result.audio.any() and len(result.live) == 1
    assert result.live[0].voice == "sv:teto"
    assert result.live[0].notes == [(0.0, 2.0, 62, "み", 100)]
    player._play_live = Mock()
    audition.play_measure(player, draft, (0, 1), 0, False, Mock())
    player._play_live.assert_called_once()


def test_tempo_changes_and_narration_do_not_shift_the_voices(player):
    score = parse("\\bpm{120}\n\\lyrics{よ}{0}{sv:gumi}\n& |1---|\n\n"
                  "\\tts{hello}{en}\n\n\\bpm{60}\n\\lyrics{み}{0}{sv:gumi}\n& |2---|")
    clip = audition.render_measure(player, score, (1, 0), 0, True)
    assert clip.lead == 2.0 and clip.length == 4.0
    assert len(clip.audio) == 6 * R and clip.live[0].notes[-1][0] == 2.0


def test_instrument_only_renders_selected_bar_and_stops_independently(player):
    score = parse("// @mixer classic\n\\bpm{120}\n& |1---|2---|3---|\n& |4---|5---|6---|")
    player._render_notes = Mock(return_value=(np.ones(R * 2, np.float32), 2))
    child = player.for_audition()
    clip = audition.render_measure(child, score, (0, 1), 1)
    assert clip.audio[R] == 1 and len(clip.audio) == R * 2
    note, = player._render_notes.call_args.args[0]
    assert note.midis == [67] and note.start_time == 0 and note.part_index == 1
    child.stop()
    assert not player._stop_requested
    with pytest.raises(InterruptedError):
        audition.render_measure(child, score, (0, 1), 1)


def test_progress_marks_visible_measure_only(player, monkeypatch):
    score = parse(SCORE)
    install(score)
    seen = []

    def play(audio, rate, stop, progress):
        assert rate == R and not stop()
        for current in (0, 2.25, 3.5, 4.0):
            progress(current, 6, "playing")

    monkeypatch.setattr(audition, "play_samples", play)
    audition.play_measure(player, score, (0, 1), 0, True, seen.append)
    assert seen == [None, .25, 1.5, None]

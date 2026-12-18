"""Regression checks for raw guitar samples and the original electric drive."""
import numpy as np
import pytest
import soundfile as sf

from src.audio.player import Player
from src.audio.sound_loader import load_sound_library
from src.core.scheduler import ScheduledNote
from src.instruments.instrument_registry import get_instrument_path_for_note


@pytest.mark.parametrize("instrument,midi", [("guitar", 76), ("guitar_string_b", 81), ("guitar_electric", 85)])
def test_high_notes_use_the_original_recording(instrument, midi):
    player = Player()
    library = get_instrument_path_for_note(instrument, midi)
    signal, rate = sf.read(load_sound_library(library)[midi], dtype="float32")
    if signal.ndim == 2:
        signal = signal.mean(axis=1)
    assert rate == player.sample_rate
    np.testing.assert_array_equal(player._load_wav(midi, instrument), signal)


@pytest.mark.parametrize("instrument", ["guitar", "guitar_electric"])
def test_guitar_chords_start_together_and_repeat_unchanged(monkeypatch, instrument):
    player = Player()
    player.sample_rate = 8
    wave = np.array([.2, -.1, .4, .3], dtype=np.float32)
    monkeypatch.setattr(player, "_load_wav", lambda *args, **kwargs: wave)
    notes = [ScheduledNote(start, .5, [60, 64, 67], volume=.5, instrument=instrument)
             for start in (0, .5)]
    audio, duration = player._render_notes(notes)
    assert duration == 1
    np.testing.assert_array_equal(audio[:-1], np.tile(wave * 1.5, 2))


def test_electric_guitar_drive_follows_the_original_soft_clipping_curve(monkeypatch):
    player = Player()
    player.sample_rate = 4
    wave = np.array([.1, -.05, .2, .15], dtype=np.float32)
    monkeypatch.setattr(player, "_load_wav", lambda *args, **kwargs: wave)
    note = ScheduledNote(0, 1, [72], volume=.25, instrument="guitar_electric", distortion=.5)
    audio, _ = player._render_notes([note])
    np.testing.assert_array_equal(audio[:-1], np.tanh(wave * .25 * 2.5 * 8))

"""The recorded guitar is available offline, repeatable, and local to a part."""
from zipfile import ZipFile

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from src.audio import guitar
from src.audio.audition import render_measure
from src.audio.performance import Attack, instrument_bus
from src.audio.player import Player
from src.core.mix import MixSettings, TrackMix, apply_mix, parse_mix
from src.core.parser import parse
from src.core.scheduler import ScheduledNote, schedule_segments
from src.core.validator import validate
from src.instruments import instrument_dialog, instrument_registry


RATE = 16000


def _hit(i, keys):
    frame = i * RATE // 4
    note = ScheduledNote(frame / RATE, .25, keys, instrument="guitar_electric")
    return Attack(frame, RATE // 4, note, i / 2)


@pytest.mark.parametrize("string", "adgb")
def test_explicit_string_tracks_use_their_recordings_and_keep_the_guitar_midi_program(string):
    from src.audio.export_midi import INSTRUMENT_TO_PROGRAM
    tag = "guitar_string_" + string
    score, errors = validate(f"& [{tag}]|1---|")
    assert not errors
    assert schedule_segments(score)[0].notes[0].instrument == tag
    assert INSTRUMENT_TO_PROGRAM[tag] == INSTRUMENT_TO_PROGRAM["guitar"]


@pytest.mark.parametrize("tag", ["guitar", "guitar_electric"])
def test_single_guitar_retains_its_sound_on_midi_import(tmp_path, tag):
    from src.audio.export_midi import export_score_to_midi
    from src.utils.midi_to_choir import midi_to_choir_text
    score = parse(f"& [{tag}]|..3/..7/.3/.#5/.7/3---|")
    path, error = export_score_to_midi(score, tmp_path / "chord.mid")
    assert not error
    imported, errors = validate(midi_to_choir_text(path))
    assert not errors
    assert imported.section_part_instruments == [{0: tag}]
    assert schedule_segments(imported)[0].notes[0].midis == [40, 47, 52, 56, 59, 64]


def test_guitar_choices_round_trip_and_preserve_other_parts():
    mix = parse_mix("// @mix P0 guitar=original\n// @mix 1 palm=42 tone=-2\n")
    assert mix.resolve(0, "guitar_electric", [0, 1]).drive == 80
    assert mix.resolve(0, "guitar", [0]).strum == 2.2
    picked = mix.resolve(1, "guitar_electric", [0, 1])
    assert picked.guitar == "shiny" and picked.palm == 42 and picked.tone == -2
    assert mix.resolve(2, "guitar_string_b", [2]).guitar == "original"
    assert parse_mix(apply_mix("& [guitar]|1---|", mix)) == mix
    for preset in ("b", "classic"):
        assert MixSettings(preset).resolve(0, "guitar_electric", [0]).guitar == "original"
        opt_in = MixSettings(preset, {0: {"guitar": "shiny"}})
        assert opt_in.resolve(0, "guitar", [0]).guitar == "shiny"


@pytest.mark.parametrize("instrument", guitar.BANKS)
def test_banks_include_all_layers_releases_and_takes(instrument):
    bank = guitar.bank_for(instrument)
    assert bank is not None
    with ZipFile(bank.path) as z:
        assert z.testzip() is None
        names = set(z.namelist())
        assert "LICENSE.txt" in names
        for take in range(4):
            for root in guitar.ROOTS:
                assert all(f"{root}_{layer}_{take}.flac" in names for layer in range(5))
            assert all(f"mute_{s}_{take}.flac" in names for s in range(1, 7))
    notes = [guitar.sample(bank, 70, 2, take, RATE) for take in range(4)]
    notes.extend(guitar.sample(bank, 70, layer, 0, RATE) for layer in (0, 1, 3, 4))
    assert len({x[:1200].tobytes() for x in notes}) == len(notes)
    assert all(np.isfinite(x).all() and not x.flags.writeable for x in notes)
    # A#4 is between recorded keys. Check tuning after sample-rate conversion.
    spectrum = np.abs(np.fft.rfft(notes[0][800:8800] * np.hanning(8000), RATE))
    assert abs(430 + np.argmax(spectrum[430:500]) - 466.16) < 4
    assert guitar.sample(bank, 92, 2, 0, RATE) is None
    assert [guitar.velocity_layer(level) for level in (.3, .5, .7, .9)] == [1, 2, 3, 4]


def test_round_robin_and_repluck_are_planned_on_the_music_clock():
    hits = [_hit(i, [69]) for i in range(5)]
    guitar.plan_picks(hits, RATE)
    takes = [hit.picks[69].take for hit in hits]
    assert len(set(takes[:4])) == 4 and takes[0] == takes[4]
    assert hits[0].picks[69].ring == 0 and not hits[0].picks[69].lift
    assert hits[-1].picks[69].lift
    chord = [_hit(0, [55, 60, 64]), _hit(1, [67]), _hit(2, [69]), _hit(5, [60])]
    guitar.plan_picks(chord, RATE)
    assert len({pick.string for pick in chord[0].picks.values()}) == 3
    assert chord[0].picks[55].ring is None
    assert chord[0].picks[64].ring == 0
    assert chord[0].picks[60].ring == RATE
    assert chord[2].picks[69].approach == -2
    assert chord[3].picks[60].approach == 0
    unison = [_hit(0, [60, 60, 67])]
    guitar.plan_picks(unison, RATE)
    assert set(unison[0].picks) == {60, 67}


def test_fretted_note_can_seek_into_a_vibrato_and_disable_it():
    hits = [_hit(0, [66]), _hit(1, [64])]
    guitar.plan_picks(hits, RATE)
    pick = hits[1].picks[64]
    audio = guitar.sample(guitar.bank_for("guitar_electric"), 64, 3, pick.take, RATE)
    x = np.column_stack([audio, audio])
    whole = guitar.lead(x, 0, RATE, RATE, RATE, pick, 1)
    np.testing.assert_array_equal(guitar.lead(x, 2600, RATE, RATE, RATE, pick, 1), whole[2600:])
    np.testing.assert_array_equal(guitar.lead(x, 0, RATE, RATE, RATE, pick, 0), x[:RATE])
    assert not np.allclose(whole, x[:RATE])


def test_palm_mute_damps_body_while_keeping_attack_and_length():
    player = Player()
    player.sample_rate = RATE
    hit = Attack(0, RATE, ScheduledNote(0, 1, [52, 59], instrument="guitar_electric"), 0)

    def render(palm):
        opt = TrackMix(guitar="shiny", drive=35, palm=palm)
        return instrument_bus(player, [hit], opt, 0, RATE)

    normal, muted = render(0), render(86)
    assert hit.picks is None
    assert normal.shape == muted.shape == (RATE, 2)
    assert np.max(np.abs(muted[:800])) > .01
    assert np.std(muted[RATE//3:]) < .1 * np.std(normal[RATE//3:])
    np.testing.assert_array_equal(normal, render(0))


@pytest.mark.parametrize("instrument", guitar.BANKS)
def test_missing_or_corrupt_bank_restores_original_and_invalidates_cache(monkeypatch, tmp_path, instrument):
    player = Player()
    player.sample_rate = RATE
    source = f"& [{instrument}] |1 2 3 5|"
    parsed = parse(source)
    stamp = guitar.cache_version(parsed)
    assert stamp and not guitar.cache_version(parse("// @mixer b\n" + source))
    assert not guitar.cache_version(parse("& |1---|"))
    original, _ = player.render_audio("// @mix 0 guitar=original\n" + source, cache=False)
    actual, _ = player.render_audio(source, cache=False)
    assert not np.allclose(actual, original)
    monkeypatch.setattr(guitar, "SOUND_LIBRARY", tmp_path)
    missing = guitar.cache_version(parsed)
    assert missing != stamp
    np.testing.assert_array_equal(player.render_audio(source, cache=False)[0], original)
    folder = tmp_path / "shinyguitar"
    folder.mkdir()
    (folder / guitar.BANKS[instrument]).write_bytes(b"broken")
    assert guitar.cache_version(parsed) != missing
    np.testing.assert_array_equal(player.render_audio(source, cache=False)[0], original)


@pytest.mark.parametrize("instrument", guitar.BANKS)
def test_measure_audition_uses_same_take_and_envelope_as_export(instrument):
    player = Player()
    player.sample_rate = RATE
    text = f"& [{instrument}] |1 1 1- |1_ 2_ 1 3 5 |3- 1- |"
    full, _ = player.render_audio(text, cache=False)
    excerpt = render_measure(player, parse(text), (0, 1), 0)
    assert excerpt.start == 2 and excerpt.length == 2
    # Excerpt endpoints have deliberate fades. Block filters settle independently.
    ref = full[2*RATE+100:4*RATE-100]
    assert np.std(excerpt.audio[100:-100] - ref) < .003 * np.std(ref)


def test_cabinet_is_resampled_or_bypassed_when_unavailable(monkeypatch, tmp_path):
    ir = guitar.cabinet(RATE)
    assert ir.ndim == 1 and np.isfinite(ir).all() and np.any(ir)
    monkeypatch.setattr(guitar, "SOUND_LIBRARY", tmp_path)
    assert guitar.cabinet(RATE) is None


def test_six_string_range_is_checked_against_selected_source(monkeypatch):
    low_e = "& [guitar] |..3---|"
    chord = "& [guitar] |..3/..7/.3/.#5/.7/3---|"
    assert not validate(low_e)[1] and not validate(chord)[1]
    assert validate("& [guitar] |..3/..4---|")[1]  # Both require the lowest string.
    assert validate("// @mixer b\n" + low_e)[1]
    assert validate("// @mix 0 guitar=original\n" + chord)[1]
    assert not validate("// @mixer b\n// @mix 0 guitar=shiny\n" + chord)[1]
    monkeypatch.setattr(instrument_registry, "guitar_bank_available", lambda inst: False)
    assert validate(chord)[1]


def test_instrument_palette_plays_guitar_chords_through_the_real_mixer(monkeypatch):
    notes = instrument_registry.parse_note_or_chord_input("E2/B2/E3/G#3/B3/E4")
    opts = MixSettings("c", {2: {"palm": 48, "mute": True}, 0: {"guitar": "original"}})
    source = instrument_dialog._guitar_preview_score("guitar", notes, opts, 2)
    score, issues = validate(source)
    assert not issues and score.mix.tracks == {0: {"palm": 48}}
    assert schedule_segments(score)[0].notes[0].midis == notes
    played = []
    device = SimpleNamespace(play=lambda audio, rate: played.append((audio, rate)), wait=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    instrument_dialog._play_preview("", notes[0], RATE, score=source)
    assert len(played) == 1 and played[0][1] == RATE
    player = Player()
    player.sample_rate = RATE
    expected, _ = player.render_audio(source, cache=False)
    assert np.any(expected)
    np.testing.assert_array_equal(played[0][0], expected)

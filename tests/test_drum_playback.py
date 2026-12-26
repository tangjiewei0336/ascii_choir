"""Exercise the bundled kit through the same lookup, mixer and MIDI paths as the editor."""
from hashlib import sha256
from pathlib import Path

import mido
import numpy as np
import pytest
import soundfile as sf

from src.audio.export_midi import export_score_to_midi
from src.audio.performance import Attack, choke_times, instrument_bus
from src.audio.player import Player
from src.audio.sound_loader import load_sound_library
from src.core.mix import TrackMix
from src.core.parser import parse
from src.core.scheduler import ScheduledNote, schedule
from src.core.validator import validate
from src.instruments import instrument_registry as registry
from src.instruments.drum_kit import KIT
from src.instruments.instrument_registry import midi_to_simplified_notation as token
from src.utils.bar_editor import BarBook
from src.utils.bar_utils import drum_octave_offset
from src.utils.midi_to_choir import midi_to_choir_text


KEYS = {28, 31, *range(35, 82)}
RATE = 16000


def test_every_bundled_key_has_a_distinct_single_hit_and_plays_in_d():
    paths = load_sound_library(registry.SOUND_LIBRARY / "drums")
    assert set(paths) == set(KIT) == KEYS
    assert len({sha256(Path(f).read_bytes()).digest() for f in paths.values()}) == len(KEYS)
    engine = Player()
    engine.sample_rate = RATE
    for midi in sorted(KEYS):
        assert registry.can_play_note("drums", midi)
        source = f"\\tonality{{D}}\n\\bpm{{240}}\n& [drums]|{token(midi)}---|"
        score, errors = validate(source)
        assert not errors
        note, = schedule(score)
        assert note.midis == [midi] and note.instrument == "drums"
        # In particular, the hand clap used to be almost a minute of audio.
        assert 0 < sf.info(paths[midi]).duration < (.6 if midi == 39 else 5)
        audio, _ = engine.render_audio(source, cache=False)
        assert np.isfinite(audio).all()
        mono = audio.mean(axis=1)
        assert np.max(np.abs(mono[:int(RATE * .015)])) > .01, midi
        assert np.sqrt(np.mean(mono[:int(RATE * .10)] ** 2)) > .012, midi


def test_toms_and_woodblocks_have_distinct_high_and_low_pitches():
    paths = load_sound_library(registry.SOUND_LIBRARY / "drums")

    def pitch(midi, low, high):
        audio, rate = sf.read(paths[midi], always_2d=True)
        tone = audio[round(.028 * rate):round(.18 * rate)].mean(axis=1)
        mag = np.abs(np.fft.rfft(tone * np.hanning(len(tone)), rate))
        return low + np.argmax(mag[low:high])

    toms = [pitch(m, 65, 235) for m in [41, 43, 45, 47, 48, 50]]
    assert min(np.diff(toms)) >= 8, toms
    assert pitch(76, 800, 2200) > pitch(77, 800, 2200) + 220


@pytest.mark.parametrize("missing", [29, 30, 32, 33, 34, 82])
def test_unavailable_key_in_chord_is_named_instead_of_becoming_piano(missing):
    assert not registry.can_play_note("drums", missing)
    assert not registry.can_play_chord("drums", [36, missing])
    _, errors = validate(f"& [drums]|..1/{token(missing)}---|")
    assert len(errors) == 1 and f"MIDI {missing}" in errors[0].message
    assert Player()._load_wav(missing, "drums") is None


def test_kit_with_missing_middle_file_or_directory(monkeypatch):
    # Also covers installations that still carry a partial older sound library.
    drums = registry.get_all_instruments()["drums"]
    partial = {"drums": dict(drums, keys=drums["keys"] - {42})}
    monkeypatch.setattr(registry, "get_all_instruments", lambda: partial)
    assert not registry.can_play_note("drums", 42)
    assert not registry.can_play_chord("drums", [36, 42])
    assert registry.can_play_chord("drums", [36, 46])
    partial.clear()
    assert Player()._load_wav(36, "drums") is None


def test_missing_hit_points_to_the_written_bar_on_the_drum_line():
    source = "// @track 1 鼓组\n\\tonality{D}\n& |1---|2---|\n& [drums]|..1---|..2/...4---|"
    _score, errors = validate(source)
    error, = errors
    assert "MIDI 29" in error.message and error.line == 4
    assert source[error.start_pos:error.end_pos].startswith("|..2/...4")


def test_editing_an_inherited_drum_part_ignores_the_key_signature():
    book = BarBook("\\tonality{D}\n& [drums]|..2---|\n\n& |..2---|")
    assert book.cell(2, 0, "..1---").pitches == ("C2",)


def test_only_linked_articulations_choke_each_other():
    hits = [Attack(i * 1000, 1000, ScheduledNote(0, .1, [m], instrument="drums"), 0, {})
            for i, m in enumerate([49, 51, 81, 46, 59, 44, 80])]
    choke_times(hits)
    assert [h.next_hit for h in hits] == [{}, {}, {"triangle": 4000}, {"hat": 2000}, {}, {}, {}]
    engine = Player()
    engine.sample_rate = RATE
    config = TrackMix(release=650)
    for index, stop in [(2, 4000), (3, 2000)]:
        hit = hits[index]
        x = instrument_bus(engine, [hit], config, hit.frame, hit.frame + RATE)
        assert x[:stop].any() and not x[stop + 500:].any()
    assert instrument_bus(engine, hits[:1], config, 0, RATE)[8000:].any()


def test_hand_percussion_has_its_own_gain_and_retains_low_mid_body():
    engine = Player()
    engine.sample_rate = RATE

    def audio(midi, perc):
        hit = Attack(0, RATE, ScheduledNote(0, 1., [midi], instrument="drums"), 0, {})
        return instrument_bus(engine, [hit], TrackMix(perc=perc, release=650), 0, RATE)

    assert np.array_equal(audio(38, -12), audio(38, 0))
    conga = audio(64, 0)
    assert 20 * np.log10(audio(64, -12).std() / conga.std()) == pytest.approx(-12, abs=.001)
    assert np.sqrt(np.mean(conga[:1600] ** 2)) > .075


@pytest.mark.parametrize("prefix,shift", [
    ("& [drums]|", 0),
    ("& [drums][15vb]|", -24),
    ("& [8vb]([drums]|(.1 .2)_ ", -12),
    ("& [drums][8vb]([8vb](1) ", -12),
    ("& [drums][8vb]([8vb](1)) ", 0),
    ("& [8va]() [15va]|", 24),
    ("& [15vb] |0---|\n& [drums] |", 0),
    ("& [15vb] |0---|\n\n[drums]| // [8va]", 0),
])
def test_palette_octave_at_incomplete_bar(prefix, shift):
    assert drum_octave_offset(prefix) == shift


def _hits(score):
    return sorted((round(n.start_time, 5), midi)
                  for n in schedule(score) if n.instrument == "drums" for midi in n.midis)


@pytest.mark.parametrize("body", [
    "& [drums]|..1 ..2 ..#4 ..#4|",
    "& |1 2 3 4|\n& [drums]|..1/..#4_ ..#4_ ..2/..#4_ ..#4_ ..1/..#6_ ..#4_ ..2/..#4_ ..#4_|",
    "& [drums]|(1 2 3)3 (#2 1 0 3)__ ..#2_ 0_ 0|",
    "& [drums]|..1---|0---|..2---|",
    "& [drums]|..1 ..2 ..#4 ..#4|\n\n& [guitar]|1 2 3 4|",
    "& |1 2 3 4|\n\n& [drums][15vb]|1 2 #4 #4|",
    "\\beat{6/8}\\bpm{160}\n& [drums]|..1 ..2 ..#4 ..#4 ..5 ..6|",
])
def test_midi_round_trip_preserves_drum_hits_and_clock(tmp_path, body):
    score = parse("\\tonality{D}\n" + body)
    path, error = export_score_to_midi(score, tmp_path / "kit.mid")
    assert not error
    midi = mido.MidiFile(path)
    active = set()
    for msg in midi:
        if not msg.is_meta and msg.channel == 9:
            if msg.type == "note_on":
                assert msg.note not in active
                active.add(msg.note)
            elif msg.type == "note_off":
                active.remove(msg.note)
    assert not active
    text = midi_to_choir_text(path)
    imported, errors = validate(text)
    assert not errors and "[drums]" in text
    assert _hits(imported) == _hits(score)


def test_channel_ten_import_handles_trigger_only_notes_and_keeps_unknown_keys(tmp_path):
    path = tmp_path / "hits.mid"
    midi = mido.MidiFile(ticks_per_beat=480)
    track = midi.add_track()
    for m, delta in [(36, 0), (46, 0), (42, 240), (42, 240), (29, 480)]:
        track.append(mido.Message("note_on", channel=9, note=m, velocity=78, time=delta))
        if m == 42:
            track.append(mido.Message("note_off", channel=9, note=m, time=0))
    midi.save(path)
    text = midi_to_choir_text(path)
    assert text.startswith("\\tonality{0}") and text.count("[drums]") == 1
    assert _hits(parse(text)) == [(0., 36), (0., 46), (.25, 42), (.5, 42), (1., 29)]
    assert "MIDI 29" in validate(text)[1][0].message

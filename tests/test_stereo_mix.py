from dataclasses import replace
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from src.audio import audio_cache, dsp, mixer, player
from src.audio.audition import render_measure
from src.audio.export_mp3 import export_audio_to_mp3, export_wav
from src.audio.performance import Attack, choke_times, instrument_bus
from src.core.mix import TrackMix
from src.core.parser import parse
from src.core.scheduler import ScheduledNote, schedule_segments
from src.voice import synthv, synthv_live
from src.voice.synthv_project import score_tracks


RATE = 16000


def _sample(midi, *args, **kwargs):
    t = np.arange(RATE * 4, dtype='f') / RATE
    s = np.sin(t * 2 * np.pi * (220 if midi < 65 else 660)) * .03
    return np.stack((s, s * .5), axis=1) if kwargs.get("stereo") else s


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_cache, "_cache_dir", lambda: tmp_path)
    (tmp_path / "stems").mkdir()
    monkeypatch.setattr(synthv, "_stem_dir", lambda: tmp_path / "stems")
    monkeypatch.setattr(synthv_live, "connected", lambda: False)
    p = player.Player(str(tmp_path))
    p.sample_rate = RATE
    monkeypatch.setattr(p, "_load_wav", Mock(side_effect=_sample))
    return p


def rms(x):
    return np.sqrt(np.mean(x**2))


def test_track_pan_gain_mute_solo_and_show_hidden_are_independent(engine):
    body = "// @mix 0 solo=1 pan=-100 send=0\n& |1---|\n& |6---|"
    x, seconds = engine.render_audio(body)
    assert seconds == 2 and x.shape == (RATE*2, 2)
    assert x.dtype == np.float32 and rms(x[:, 0]) > .005
    assert np.abs(x[:, 1]).max() < 1e-7
    np.testing.assert_array_equal(x, engine.render_audio("// @hide 0\n" + body)[0])
    q = engine.render_audio("// @mix 0 gain=-9.6\n" + body)[0]
    assert rms(q) / rms(x) == pytest.approx(10 ** (-6/20), abs=.002)
    y = engine.render_audio(body.replace("solo=1", "mute=1"))[0]
    assert rms(y[:, 1]) > .002
    z = engine.render_audio("// @mix 1 mute=1\n" + body.replace("solo=1", "mute=1"))[0]
    assert not z.any()
    assert engine.render_audio("// @mixer classic\n& |1---|")[0].ndim == 1


def test_stereo_cache_hit_preserves_narration_timing(engine, monkeypatch):
    text = "& |1---|\n\n\\tts{A}{ja}\n\n& |2---|"
    speech = np.linspace(0, .25, RATE//3, dtype='f')
    mock = Mock(return_value=(speech, .9))
    monkeypatch.setattr(player, "generate_tts_audio", mock)
    x, duration = engine.render_audio(text)
    assert duration == len(x)/RATE and x.shape == (RATE*4+len(speech), 2)
    np.testing.assert_array_equal(x[2*RATE:2*RATE+len(speech), 0], speech)
    np.testing.assert_array_equal(x[2*RATE:2*RATE+len(speech), 1], speech)
    timing = engine.playback_timing
    assert sum(t for t, _ in timing) == len(speech)/RATE
    assert sum(m for _, m in timing) == 4
    np.testing.assert_array_equal(x, engine.render_audio(text)[0])
    assert engine.playback_timing == timing and mock.call_count == 1


def test_imported_singers_keep_offsets_and_mixer_edits_do_not_trigger_synthesis(engine, monkeypatch):
    engine.sample_rate = 44100
    text = ("\\lyrics{が/お}{0}{sv:teto}{0}{100}\n\\lyrics{あ/い}{1}{sv:gumi}{0}{80}\n"
            "& |1---|2---|\n& |2---|4---|")
    t = np.arange(4 * 44100) / 44100
    a, b = [.04 * np.sin(2*np.pi*freq*t).astype('f') for freq in (220, 550)]
    path = synthv._stem_file(score_tracks(text, None))
    np.savez(path, a, b)
    engine._load_wav = Mock(side_effect=AssertionError("unexpected instrument"))
    monkeypatch.setattr(synthv, "synthesize_tracks", Mock(side_effect=AssertionError("unexpected synth")))
    monkeypatch.setattr(synthv_live, "connected", lambda: True)
    source = "// @mix 0 pan=-100 send=0\n// @mix 1 pan=100 send=0\n" + text
    whole, duration, live = engine._prepare_mix(source, playback=True)
    assert duration == 4. and not live
    peaks = np.abs(np.fft.rfft(whole, axis=0)).argmax(axis=0)
    np.testing.assert_allclose(peaks / duration, [220, 550], atol=.5)
    clip = render_measure(engine, parse(source), (0, 1), None)
    assert clip.start == 2 and not clip.live
    middle = slice(300, -300)
    np.testing.assert_allclose(clip.audio[middle], whole[88200:][middle], atol=.0005)
    mute = parse("// @mix 0 mute=1\n" + source)
    solo = render_measure(engine, mute, (0, 1), 0)
    assert rms(solo.audio[:, 0]) > .01 and rms(solo.audio[:, 1]) < 1e-6
    quieter = engine.render_audio("// @mix 0 gain=-12\n" + source)[0]
    assert rms(quieter[:, 0]) < rms(whole[:, 0]) * .35
    assert path.is_file()


def test_live_voices_obey_mute_solo_and_instrument_exclusion(engine, monkeypatch):
    monkeypatch.setattr(synthv_live, "connected", lambda: True)
    text = ("// @mix 0 mute=1\n// @mix 1 gain=-6 expression=0\n"
            "\\lyrics{あ}{0}{sv:teto}\n\\lyrics{い}{1}{sv:gumi}{0}{100}\n"
            "& |1---|\n& |2---|\n& |6---|")
    audio, seconds, live = engine._prepare_mix(text, playback=True)
    assert seconds == 2 and audio.shape == (2*RATE, 2)
    assert [t.part for t in live] == [1] and live[0].notes[0][-1] == 50
    assert {call.args[0] for call in engine._load_wav.call_args_list} == {69}
    assert not engine._prepare_mix("// @mix 2 solo=1\n" + text, playback=True)[2]


def test_dry_tracks_solo_and_singer_batches_are_time_aligned(engine, monkeypatch):
    text = ("\\lyrics{あ}{0}{sv:teto}\n\\lyrics{い}{1}{sv:gumi}{0}{100}\n"
            "& |1---|\n& |2---|\n& |6---|")
    def synth(tracks, rate, **kwargs):
        return [_sample(60 if tr.part == 0 else 69)[:2*rate] for tr in tracks]
    mock = Mock(side_effect=synth)
    monkeypatch.setattr(synthv, "synthesize_tracks", mock)
    result = engine.render_audio(text)
    assert len(mock.call_args.args[0]) == 2 and result[0].shape == (2*RATE, 2)
    engine.render_audio(text)
    mock.assert_called_once()
    engine.render_audio("// @mix 2 solo=1\n" + text)
    mock.assert_called_once()
    engine.prepare_playback()
    engine.stop()
    assert engine.render_audio(text) is None


def test_plugin_only_rerenders_changed_dry_tracks(engine, monkeypatch):
    text = ("\\lyrics{あ}{0}{sv:teto}\n\\lyrics{い}{1}{sv:gumi}{0}{100}\n"
            "& |1---|\n& |2---|")
    data = np.sin(2*np.pi*220*np.arange(88200)/44100).astype("f")*.1
    synth = Mock(side_effect=lambda tracks, *_: [data for tr in tracks])
    monkeypatch.setattr(synthv, "_render_plugin", synth)
    monkeypatch.setattr(synthv, "_plugin_version", lambda voice: voice + "-fixture")
    monkeypatch.setattr(synthv, "verified", lambda voice: True)
    engine.render_audio(text)
    assert len(synth.call_args.args[0]) == 2
    engine.render_audio("// @mix 0 gain=4\n" + text.replace("{100}", "{85}"))
    engine.render_audio("// @mix 0 solo=1\n" + text)
    synth.assert_called_once()
    engine.render_audio(text.replace("い", "き"))
    assert synth.call_count == 2
    assert [t.voice for t in synth.call_args.args[0]] == ["sv:gumi"]


def test_guitar_strum_and_sustain_are_bounded_repeatable_and_note_relative(engine):
    note = ScheduledNote(0., 6., [60, 64, 67], instrument="guitar_electric")
    hit = Attack(0, 6*RATE, note, 0)
    cfg = TrackMix(strum=9, humanize=40, sustain=94, attack=.5, release=20)
    x = instrument_bus(engine, [hit], cfg, 0, 6 * RATE)
    dry = instrument_bus(engine, [hit], TrackMix(), 0, 6 * RATE)
    assert rms(x[1:100]) < rms(dry[1:100]) and not dry[4 * RATE:].any()
    assert rms(x[4 * RATE:]) > .003
    assert np.isfinite(x).all()
    sub = instrument_bus(engine, [hit], cfg, 4*RATE, 6*RATE)
    np.testing.assert_allclose(sub, x[-2*RATE:], atol=1e-6)
    assert not np.allclose(x, instrument_bus(engine, [hit], replace(cfg, strum=0), 0, 6*RATE))


def test_closed_hat_chokes_open_hat_only(engine):
    hits = [Attack(i*800, 800, ScheduledNote(i*.05, .05, [m], instrument="drums"), 0, {})
            for i, m in enumerate([46, 36, 42])]
    choke_times(hits)
    assert hits[0].next_hit == {"hat": 1600}
    assert hits[1].next_hit == {}
    cfg = TrackMix(release=650)
    x = instrument_bus(engine, hits[:1], cfg, 0, RATE)
    assert x[:1600].any() and not x[2500:].any()
    y = instrument_bus(engine, hits[1:2], cfg, 0, RATE)
    assert y[2500:].any()


def test_concurrent_and_serial_blocks_are_identical_and_can_stop(engine, monkeypatch):
    line = "|".join(["1/3/5---", "2/4/6---"] * 6)
    music = "\n".join(f"& [{inst}] |{line}|" for inst in ("guitar_electric", "bass_electric", "grand_piano"))
    score = parse(music)
    job = mixer.Ensemble(engine, score, schedule_segments(score))
    monkeypatch.setattr(mixer.os, "cpu_count", lambda: 12)
    a = job.render()
    monkeypatch.setattr(mixer.os, "cpu_count", lambda: 1)
    np.testing.assert_array_equal(a, job.render())
    assert np.isfinite(a).all() and np.max(abs(a)) <= .86
    engine.stop()
    with pytest.raises(InterruptedError):
        job.render()


def test_pcm24_and_mp3_keep_channels_and_limit_outliers(tmp_path):
    data = np.stack((_sample(60)[:RATE], _sample(70)[:RATE]), axis=1)
    data[120, 1] = 8
    data = dsp.limit_peaks(data, RATE)
    assert np.max(abs(data)) <= .861
    path = export_wav(data, RATE, tmp_path / "立体.wav")
    assert sf.info(path).subtype == "PCM_24"
    restored, rate = sf.read(path)
    assert rate == RATE and restored.shape == data.shape
    np.testing.assert_allclose(data, restored, atol=2.e-7)
    if "MP3" in sf.available_formats():
        mp3, ok = export_audio_to_mp3(data, RATE, tmp_path / "编码.mp3")
        assert ok and sf.info(mp3).channels == 2

from queue import SimpleQueue

import numpy as np
import pytest
import soundfile as sf

from src.audio.mix_preview import Preview, preview_mix
from src.audio.player import Player
from src.audio.spectrum import analyze, reference
from src.core.parser import parse


def tone(freq, rate=44100):
    return .25*np.sin(2*np.pi*freq*np.arange(rate)/rate)


@pytest.mark.parametrize("freq,band", [(65, 0), (170, 1), (440, 2), (1100, 3),
                                       (3000, 4), (6000, 5), (12000, 6)])
def test_spectrum_level_invariant_and_stereo_metrics(freq, band):
    x = tone(freq)
    m = analyze(x, 44100)
    assert np.argmax(m.bands) == band and m.bands[band] > -.05
    assert m.seconds == 1 and m.side == 0 and m.peak == pytest.approx(-12.04, abs=.02)
    stereo = analyze(np.column_stack((x, -x))*.5, 44100)
    assert stereo.side == pytest.approx(100)
    np.testing.assert_allclose(stereo.bands, m.bands, atol=1e-5)
    assert m.rms - stereo.rms == pytest.approx(6.02, abs=.01)


def test_silence_errors_and_cancel():
    m = analyze(np.zeros(1), 44100)
    assert m.side == 0 and m.peak == m.rms == -120. and max(m.bands) == -120.
    for x in [np.ones((4, 3)), np.array([]), np.array([np.inf])]:
        with pytest.raises(ValueError):
            analyze(x, 44100)
    with pytest.raises(InterruptedError):
        analyze(tone(50), 44100, cancelled=lambda: True)


def test_reference_resamples_and_compares_matching_region(tmp_path):
    path = tmp_path/"分段.wav"
    sf.write(path, np.hstack([tone(440, 48000), tone(6000, 48000)]), 48000)
    current = reference(path, start=1., duration=.75)
    assert current.seconds == .75 and np.argmax(current.bands) == 5
    with pytest.raises(InterruptedError):
        reference(path, cancelled=lambda: True)
    with pytest.raises(ValueError):
        reference(path, start=3.)


def test_whole_draft_does_not_write_empty_document_cache(tmp_path, monkeypatch):
    p = Player(str(tmp_path))
    p._load_wav = lambda *a, **kw: tone(440).astype('f')
    monkeypatch.setattr("src.audio.player.save_audio_to_cache", lambda *a, **kw: pytest.fail("draft cached"))
    monkeypatch.setattr("src.audio.player.get_cached_audio_with_timing", lambda *a, **kw: pytest.fail("cache used"))
    out = SimpleQueue()
    request = Preview((0, 0), whole=True, listen=False)
    preview_mix(p, parse("& |1---|"), request, out)
    messages = {}
    while not out.empty():
        k, v = out.get()
        messages[k] = v
    assert "error" not in messages
    assert not messages["done"] and messages["mix"].seconds == 2
    assert np.argmax(messages["mix"].bands) == 2

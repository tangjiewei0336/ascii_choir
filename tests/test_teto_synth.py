"""用临时合成的测试信号验证变调，不分发声库文件。"""
import struct
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from src.voice import teto_bank, teto_synth


@pytest.fixture
def bank(tmp_path):
    rate = 44100
    signal = 0.3 * np.sin(2 * np.pi * 300 * np.arange(rate // 2) / rate)
    sf.write(tmp_path / "_あ.wav", signal, rate)
    header = struct.pack("<8sId16xi", b"FREQ0003", 256, 300, 87)
    (tmp_path / "_あ_wav.frq").write_bytes(header + struct.pack("<dd", 300, 1) * 87)
    (tmp_path / "oto.ini").write_text(
        "_あ.wav=あ,0,80,40,10,20\n_あ.wav=し,0,140,40,90,20\n", encoding="cp932"
    )
    with patch.object(teto_bank, "bank_dir", return_value=tmp_path):
        yield tmp_path


def test_pitch_duration_silence_and_kana(bank):
    rate = 24000
    notes = [(0.25, 1.0, 69, "ア", 100), (1.25, 0.25, None, "", 60)]
    audio = teto_synth.synthesize(notes, rate)
    assert audio.dtype == np.float32 and len(audio) == int(1.5 * rate)
    assert not audio[:rate // 4].any() and not audio[5 * rate // 4:].any()
    # 从 300 Hz 升至 A4，截取颤音前的一段。
    body = audio[int(0.35 * rate):int(0.55 * rate)]
    peak = np.argmax(abs(np.fft.rfft(body * np.hanning(len(body)), n=rate)))
    assert abs(peak - 440) <= 2
    assert np.max(abs(audio)) <= 1
    romaji = teto_synth.synthesize([(0.25, 1, 69, "a", 50)], rate)
    np.testing.assert_allclose(romaji, audio[:len(romaji)] * 0.5)


def test_mute_does_not_cut_previous_note(bank):
    first = [(0, 0.5, 60, "あ", 100)]
    before = teto_synth.synthesize(first, 44100)
    both = teto_synth.synthesize(first + [(0.5, 0.5, 64, "し", 0)], 44100)
    np.testing.assert_array_equal(both[:len(before)], before)
    assert not both[len(before):].any()


def test_unknown_lyric_and_damaged_source(bank):
    with pytest.raises(teto_bank.TetoError, match="没有"):
        teto_synth.synthesize([(0, 1, 60, "没有", 100)], 44100)
    (bank / "_あ_wav.frq").write_bytes(b"corrupt")
    with pytest.raises(teto_bank.TetoError, match="重新安装"):
        teto_synth.synthesize([(0, 1, 60, "あ", 100)], 44100)

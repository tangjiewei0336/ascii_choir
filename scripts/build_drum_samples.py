"""Prepare individual CC0 drum hits. Sources and revisions are in sound_library/drums/README.md."""
from __future__ import annotations

import argparse
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy import signal
import soundfile as sf


RATE = 44100
DEFAULT = Path(__file__).resolve().parents[1] / "sound_library" / "drums"
VCSL = "VCSL/Idiophones/Struck Idiophones/"
VIRT = "virtuosity_drums/Samples/"
OH = VIRT + "oh/"
CLOSE = VIRT + "perc/close/"
PERC = VIRT + "perc/oh/"
SWIRLY = "karoryfer.swirly-drums/Samples/"

# MIDI key: source, maximum length (s), loudest 50 ms RMS (dBFS).
# Existing kick 36, snares, bell and crashes retain their recordings.
SOUNDS = {
    28: (VCSL + "Slapstick/slapstick_rr2.wav", .32, -19),
    31: ("VCSL/Membranophones/Struck Membranophones/Legacy Snares/drum1/snare1_click3.wav", .26, -19),
    35: (VIRT + "kickmic/kick/kickmic_kick_snoff_vl4_rr1.flac", .8, -7),
    37: (OH + "snare/oh_snare_crossstick_vl13.flac", .36, -21),
    39: (VCSL + "Claps/Clap_rr3.wav", .38, -16),
    41: (OH + "ltom/oh_ltom_center_vl13.flac", 1.2, -10),
    42: (OH + "hh/oh_hh_closed_vl4_rr1.flac", .35, -23),
    43: (OH + "ltom/oh_ltom_center_vl15.flac", 1.1, -10),
    44: (OH + "hh/oh_hh_pedal_vl3_rr3.flac", .38, -24),
    45: (OH + "ltom/oh_ltom_center_vl12.flac", .95, -10),
    46: (OH + "hh/oh_hh_open_vl4_rr1.flac", 1.65, -21),
    47: (OH + "htom/oh_htom_center_vl12.flac", .85, -10),
    48: (OH + "htom/oh_htom_center_vl15.flac", .8, -10),
    50: (OH + "htom/oh_htom_center_vl13.flac", .75, -10),
    51: (OH + "ride/oh_ride_ride_vl3_rr2.flac", 2.2, -21),
    52: (SWIRLY + "china/china_vl12_rr2.wav", 2.65, -18),
    54: (CLOSE + "tambourine/Tamb1_Shake_rr4_Close.wav", .75, -19),
    55: (SWIRLY + "splash/splash_vl12_rr2.wav", 1.4, -18),
    56: (CLOSE + "cowbell/Cowbell1_Normal_v3_rr1_Close.wav", .65, -18),
    58: (CLOSE + "vibraslap/Vibraslap1_1_Hit_71_127_rr1_Close.wav", 1.3, -20),
    59: (OH + "flatride/oh_flatride_ride_vl3_rr1.flac", 2.1, -21),
    60: (CLOSE + "bongoh/BongoH_Hit1_v3_rr3_Close.wav", .5, -14),
    61: (CLOSE + "bongol/BongoL_Hit1_v3_rr2_Close.wav", .5, -14),
    62: (CLOSE + "conga/Conga_17_HitHM1_71_127_rr2_Close.wav", .42, -15),
    63: (CLOSE + "conga/Conga_22_HitN_101_127_rr1_Close.wav", .68, -13),
    64: (CLOSE + "tumba/Tumba_24_HitN_101_127_rr1_Close.wav", .74, -13),
    65: (PERC + "timbales/timb13_vl5_rr3.wav", .84, -15),
    66: (PERC + "timbales/timb14_vl4_rr2.wav", .92, -15),
    67: (CLOSE + "agogo/Agogo_High_v3_rr4_Close.wav", .64, -20),
    68: (CLOSE + "agogo/Agogo_Low_v2_rr2_Close.wav", .74, -20),
    69: (CLOSE + "cabasa/Cabasa1_Rub_v2_rr4_Close.wav", .48, -20),
    70: (CLOSE + "shaker/LShaker_Shake1D_rr2_Close.wav", .5, -21),
    71: (CLOSE + "whistle/Close_BallWhistle_Short-003.wav", .5, -22),
    72: (CLOSE + "whistle/Close_BallWhistle_Long-001.wav", 1.2, -22),
    73: (CLOSE + "guiro/Guiro_Fast_rr3_Close.wav", .46, -20),
    74: (CLOSE + "guiro/Guiro_Med_rr2_Close.wav", .95, -20),
    75: (CLOSE + "claves/Claves1_Hit_v3_rr3_Close.wav", .36, -19),
    76: (PERC + "woodblock/woodblock_hi_vl5_rr1.wav", .58, -18),
    77: (PERC + "woodblock/woodblock_lo_vl5_rr2.wav", .6, -18),
    78: (PERC + "cuica/Long_p7_Main_vl1_rr1.wav", .36, -17),
    79: (PERC + "cuica/Long_p2_Main_vl1_rr2.wav", .72, -17),
    80: (CLOSE + "triangle/Triangle1_HitM_v1_rr1_Close.wav", .52, -20),
    81: (CLOSE + "triangle/Triangle1_Hit_v2_rr2_Close.wav", 2.1, -20),
}

# Source and target pitches in Hz. Use independently recorded hits for each tom.
TUNING = {41: (115, 87), 43: (115, 101), 45: (115, 116), 47: (181, 136),
          48: (183, 157), 50: (183, 181), 76: (1400, 1600), 77: (1400, 1100)}


def read(path, ratio=1.):
    x, rate = sf.read(path, dtype="float32", always_2d=True)
    conversion = Fraction(RATE * ratio / rate).limit_denominator(500)
    x = signal.resample_poly(x, conversion.numerator, conversion.denominator, axis=0)
    if not x.size or not np.isfinite(x).all() or not x.any():
        raise ValueError(f"Invalid percussion source {path}")
    return x


def prepare(root, midi):
    filename, seconds, target = SOUNDS[midi]
    original, tuned = TUNING.get(midi, (1, 1))
    x = read(root / filename, original / tuned)
    if midi == 35:
        # Same strike, with overheads added to the close kick microphone.
        room = read(root / OH / "kick/oh_kick_snoff_vl4_rr1.flac")
        n = min(len(room), len(x))
        x = x[:n] + room[:n] * 2.6
    elif midi == 39:
        for index, delay, level in [(2, .008, .67), (6, .017, .52)]:
            hand = read(root / VCSL / f"Claps/Clap_rr{index}.wav")
            start = round(delay * RATE)
            n = min(len(x) - start, len(hand))
            x[start:start+n] += hand[:n] * level

    cutoff = 30 if midi == 35 or midi in TUNING else 200 if midi in (42, 44, 46, 51, 52, 55, 59) else 65
    x = signal.sosfilt(signal.butter(2, cutoff, "highpass", fs=RATE, output="sos"), x, axis=0)
    # Drop microphone pre-roll while retaining the start of each transient.
    peak = np.max(np.abs(x), axis=1)
    first = np.flatnonzero(peak >= .075 * peak.max())[0]
    start = max(0, first - round(.0015 * RATE))
    x = x[start:start+round(seconds * RATE)]
    fade = min(len(x) // 4, round(.22 * RATE))
    x[-fade:] *= np.linspace(1, 0, fade)[:, None]
    window = round(.05 * RATE)
    energy = np.r_[0., np.cumsum(x.mean(axis=1)**2)]
    loudest = np.sqrt((energy[window:] - energy[:-window]).max() / window)
    # A few samples at the tip of the stick can be 30 dB above the ride.
    # Round off just those outliers instead of losing the ringing part.
    x *= 10 ** (target / 20) / loudest
    if np.max(np.abs(x)) > .94:
        core = np.clip(x, -.68, .68)
        x = core + .26 * np.tanh((x - core) / .26)
    return x


def build(root, output):
    licenses = [(root / f).read_bytes() for f in (
        "VCSL/LICENSE", "karoryfer.swirly-drums/license", "virtuosity_drums/LICENSE")]
    if not all(data == licenses[0] and b"CC0 1.0 Universal" in data for data in licenses):
        raise ValueError("Check the source licenses and revisions")
    output.mkdir(parents=True, exist_ok=True)
    for midi in SOUNDS:
        x = prepare(root, midi)
        sf.write(output / f"German Concert D {midi:03d} 083.wav", x, RATE, subtype="PCM_16")
    (output / "CC0.txt").write_bytes(licenses[0])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    args = parser.parse_args()
    build(args.sources, args.output)

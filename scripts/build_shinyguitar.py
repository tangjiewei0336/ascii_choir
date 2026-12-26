"""Pack the CC0 Shinyguitar single notes for offline use. See sound_library/shinyguitar."""
from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import numpy as np
from scipy import signal
import soundfile as sf


REVISION = "57243cca85277dbcc120ce17c6178032f93c80f3"
ARCHIVE_SHA256 = "33770fa740eb306dd8ef2cc863604e45c99dc296b135786a39563683ea8f10fa"
PREFIX = f"karoryfer.shinyguitar-{REVISION}/"
KEYS = (37, 40, *range(42, 85, 3))
NOTES = "db2 e2 gb2 a2 c3 eb3 gb3 a3 c4 eb4 gb4 a4 c5 eb5 gb5 a5 c6".split()
DESTINATION = Path(__file__).resolve().parents[1] / "sound_library" / "shinyguitar"
RATE = 22050
BODY = slice(440, 6600)  # Approximately 20–300 ms at 22.05 kHz.


def recording(source: bytes):
    samples, rate = sf.read(BytesIO(source), dtype="float32")
    if rate != 2 * RATE or samples.ndim != 1:
        raise ValueError("Expected a single 44.1 kHz microphone or pickup recording")
    # Keep the original pick and a real decay, fading only the far end.
    x = signal.resample_poly(samples[:4 * rate], 1, 2)
    return signal.sosfilt(signal.butter(2, 48, "highpass", fs=RATE, output="sos"), x)


def acoustic_body(mic, pickup, midi):
    """Support weak fundamentals with the low band of the same recorded take."""
    f0 = 440 * 2 ** ((midi - 69) / 12)
    cutoff = min(1400., 1.45 * f0 + 20)
    low = signal.sosfilt(signal.butter(3, cutoff, fs=RATE, output="sos"), pickup)
    # Align polarity and phase on the sounding body. Never move the mic attack.
    a, b = mic[BODY], low[BODY]
    span = round(min(.003, .25 / f0) * RATE)
    corr = signal.correlate(a, b, method="fft")[len(a)-1-span:len(a)+span]
    best = np.argmax(np.abs(corr))
    offset = best - span
    src, dst = max(0, -offset), max(0, offset)
    n = min(len(mic) - dst, len(low) - src)
    scale = np.linalg.norm(a) / max(np.linalg.norm(b), np.linalg.norm(pickup[BODY]) / 3, 1e-9)
    amount = .40 + .20 * np.clip((57 - midi) / 12, 0., 1.)
    mic[dst:dst+n] += low[src:src+n] * (amount * scale * np.sign(corr[best]))
    return mic


def encode(x, electric: bool, layer: int) -> bytes:
    if layer:
        # Calibrate body level, ignoring short pick peaks. The score already
        # supplies linear dynamics. Keep the timbral differences between takes.
        rms = np.sqrt(np.mean(x[BODY] ** 2))
        db = (-24 if electric else -20) + (layer - 2.5) * .65
        x *= min(10 ** (db / 20) / rms, .96 / np.max(np.abs(x)))
    else:
        x *= .10 / np.max(np.abs(x))
    fade = min(len(x) // 5, 4400 if layer else 440)
    x[-fade:] *= np.linspace(1, 0, fade)
    stream = BytesIO()
    sf.write(stream, x, RATE, format="FLAC", subtype="PCM_16")
    return stream.getvalue()


def build(path: Path, destination: Path):
    digest = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != ARCHIVE_SHA256:
        raise ValueError(f"Expected the Shinyguitar source ZIP at revision {REVISION}")
    destination.mkdir(exist_ok=True, parents=True)
    with ZipFile(path) as source:
        license_text = source.read(PREFIX + "LICENSE")
        (destination / "LICENSE.txt").write_bytes(license_text)
        for channel, name in enumerate(("acoustic", "electric"), start=1):
            target = destination / f"{name}.zip"
            with ZipFile(target.with_suffix(".tmp"), "w") as out:
                out.writestr(ZipInfo("LICENSE.txt"), license_text)
                for key, note in zip(KEYS, NOTES):
                    for layer in range(5):
                        velocity = f"vl{layer}" if layer else "release"
                        for take in range(4):
                            filename = f"{note}_{velocity}_rr{take+1}_{channel}.wav"
                            wave = recording(source.read(f"{PREFIX}Samples/{name}/{filename}"))
                            if channel == 1 and layer:
                                pair = f"{note}_{velocity}_rr{take+1}_2.wav"
                                pickup = recording(source.read(f"{PREFIX}Samples/electric/{pair}"))
                                wave = acoustic_body(wave, pickup, key)
                            data = encode(wave, channel == 2, layer)
                            out.writestr(ZipInfo(f"{key}_{layer}_{take}.flac"), data)
                for string in range(1, 7):
                    for take in range(4):
                        filename = f"mute_string{string}_rr{take+1}_{channel}.wav"
                        wav = recording(source.read(f"{PREFIX}Samples/{name}/{filename}"))
                        data = encode(wav, channel == 2, 0)
                        out.writestr(ZipInfo(f"mute_{string}_{take}.flac"), data)
            target.with_suffix(".tmp").replace(target)
            print(target, target.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Path to the pinned upstream source ZIP")
    parser.add_argument("--output", type=Path, default=DESTINATION)
    args = parser.parse_args()
    build(args.source, args.output)

"""On-demand spectrum comparison. Never run FFTs inside the playback callback."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np

EDGES = (20, 100, 250, 700, 1600, 4000, 8000, 20000)
BANDS = ("20–100", "100–250", "250–700", "700–1.6k", "1.6–4k", "4–8k", "8–20k")


@dataclass(frozen=True)
class Spectrum:
    seconds: float
    bands: tuple[float, ...]  # dB relative to total power in the displayed range
    peak: float
    rms: float
    side: float


def _db(power):
    return 10 * np.log10(np.maximum(1.e-12, power))


def analyze(audio, rate, cancelled=None):
    """Energy fractions are independent of level, and include both channels."""
    a = np.asarray(audio, dtype='f')
    if a.ndim == 1:
        a = a[:, None]
    if a.ndim != 2 or a.shape[1] not in (1, 2) or len(a) == 0 or rate <= 0:
        raise ValueError("请提供非空的单声道或立体声音频。")
    n = 4096 if rate >= 32000 else 2048
    taper = np.hanning(n).astype('f')
    cuts = np.searchsorted(np.fft.rfftfreq(n, 1/rate), EDGES)
    sums = np.zeros(n // 2 + 1, dtype='d')
    peak = power = side = 0.
    hop = n // 2
    for offset in range(0, len(a), hop * 128):
        if cancelled and cancelled():
            raise InterruptedError
        data = a[offset:offset+128*hop]
        if not np.isfinite(data).all():
            raise ValueError("音频包含无效采样。")
        peak = max(peak, float(np.abs(data).max()))
        power += float(np.square(data).sum(dtype='d'))
        if data.shape[1] == 2:
            side += .5 * float(np.square(data[:, 0] - data[:, 1]).sum(dtype='d'))
        # Overlap by a half-window, including the leading and trailing half frames.
        chunk = a[max(0, offset-hop):offset+len(data)+hop]
        chunk = np.pad(chunk, ((max(0, hop-offset), max(0, offset+len(data)+hop-len(a))), (0, 0)))
        windows = np.lib.stride_tricks.sliding_window_view(chunk, n, axis=0)[::hop]
        if offset + len(data) < len(a):
            windows = windows[:128]
        sums += np.sum(np.abs(np.fft.rfft(windows * taper)) ** 2, axis=(0, 1), dtype='d')
    energy = np.diff(np.r_[0., sums.cumsum()][cuts])
    relative = _db(energy / max(1.e-16, energy.sum()))
    return Spectrum(len(a)/rate, tuple(map(float, relative)), float(_db(peak**2)),
                    float(_db(power / a.size)), 100 * side / max(1.e-15, power))


def reference(path, start=0., duration=None, cancelled=None):
    """Decode a local song or an aligned excerpt into a 44.1 kHz stereo analysis."""
    import av
    rate = 44100
    begin = max(0, round(rate * start))
    stop = None if duration is None else begin + round(duration * rate)
    chunks = []
    position = 0
    # Restrict inputs to the selected file. No external URLs, attachments or playlists.
    with Path(path).open("rb") as f, av.open(f, options={"protocol_whitelist": "file"}) as source:
        if not source.streams.audio:
            raise ValueError("没有找到音频流。")
        resampler = av.AudioResampler(format="fltp", layout="stereo", rate=rate)
        for frame in source.decode(audio=0):
            if cancelled and cancelled():
                raise InterruptedError
            for part in resampler.resample(frame):
                end = position + part.samples
                if end > begin and (stop is None or position < stop):
                    a = max(0, begin-position)
                    b = end-position if stop is None else min(end-position, stop-position)
                    chunks.append(part.to_ndarray()[:, a:b].T.copy())
                position = end
            if stop is not None and position >= stop:
                break
        else:
            for part in resampler.resample(None):
                if position + part.samples > begin:
                    chunks.append(part.to_ndarray()[:, max(0, begin-position):].T.copy())
                position += part.samples
    if not chunks:
        raise ValueError("参考音频不覆盖当前片段，请检查起始偏移。")
    audio = np.concatenate(chunks)
    if stop is not None:
        audio = audio[:stop-begin]
    return analyze(audio, rate, cancelled)

"""Block DSP for the local stereo mixer. Audio is float32, frames first."""
from functools import lru_cache
from math import cos, pi, sin, sqrt

import numpy as np
from scipy import ndimage, signal


def gain(db):
    return 10.0 ** (db / 20.0)


def stereo(x, pan=0., width=100.):
    """Equal power panning of the mid signal. Retain the sample's natural sides."""
    angle = (pan / 100 + 1) * pi / 4
    if x.ndim == 1:
        mid, side = x, 0.
    else:
        mid = (x[:, 0] + x[:, 1]) * .5
        # At either hard stop the whole dry signal goes to just one speaker.
        side = (x[:, 0] - x[:, 1]) * (.005 * width * cos(pan * pi / 200))
    return np.column_stack((mid * (sqrt(2) * cos(angle)) + side,
                            mid * (sqrt(2) * sin(angle)) - side))


@lru_cache(maxsize=128)
def _eq(rate, freq, q, db):
    a = 10 ** (db / 40)
    h = 2 * pi * freq / rate
    s, c = sin(h) / (2 * q), -2 * cos(h)
    return (np.array([[1+s*a, c, 1-s*a, 1+s/a, c, 1-s/a]]) / (1+s/a)).astype('f')


def bell(x, rate, freq, q, db):
    if not db or freq >= .49 * rate:
        return x
    return signal.sosfilt(_eq(rate, freq, q, db), x, axis=0)


@lru_cache(maxsize=64)
def _filter(rate, freq, kind):
    return signal.butter(2, freq, btype=kind, fs=rate, output="sos").astype('f')


def filt(x, rate, freq, kind="highpass"):
    if isinstance(freq, tuple):
        if freq[0] >= .48 * rate:
            return np.zeros_like(x)
        freq = (freq[0], min(freq[1], .48 * rate))
    elif freq >= .48 * rate:
        return x
    return signal.sosfilt(_filter(rate, freq, kind), x, axis=0)


def _frames(x, size):
    rest = (-len(x)) % size
    if rest:
        x = np.pad(x, ((0, rest), (0, 0)))
    return x.reshape(-1, size * 2)


def expand(values, n, step):
    return np.interp(np.arange(n), np.arange(len(values))*step + (step-1)*.5,
                     values).astype('f')[:, None]


def envelope(x, rate, window=.07, release=.10):
    """A stereo-linked detector at ~400 Hz. Both channels share a gain curve."""
    size = max(1, round(rate / 400))
    energy = np.mean(np.square(_frames(x, size)), axis=1)
    w = max(1, round(window * rate / size))
    r = max(1, round(release * rate / size))
    level = ndimage.uniform_filter1d(energy, w, mode="nearest", origin=max(0, w//2-5))
    level = ndimage.maximum_filter1d(level, max(1, r//2), mode="nearest", origin=max(0, r//4-1))
    return 10 * np.log10(np.maximum(level, 1.e-11)), size


def compress(x, rate, amount, threshold, makeup=2., window=.07, release=.11, limit=6.):
    if amount <= 0:
        return x
    level, step = envelope(x, rate, window, release)
    v = level - threshold
    knee = np.where(v > 3, v, np.maximum(0, v + 3) ** 2 / 12)
    reduction = np.minimum(limit, knee * min(.9, amount / 100))
    smooth = max(3, round(.42 * release * rate / step))
    reduction = ndimage.uniform_filter1d(reduction, smooth, mode="nearest")
    return x * expand(gain(makeup * min(1., amount/25.) - reduction), len(x), step)


def acoustic_body(x, rate, tone):
    """The microphone track already contains the soundboard and pick noise."""
    x = filt(x, rate, 68)
    x = bell(x, rate, 285, .87, -1.5)
    x = bell(x, rate, 2350, .76, tone - 1.8)
    return filt(x, rate, 8700, "lowpass")


def _pickup_amp(x, rate, drive, pedal):
    """One nonlinear stage for all strings, then a measured speaker response."""
    from src.audio.guitar import cabinet

    x = filt(x, rate, 87)
    x = bell(x, rate, 225, .82, -2.6)
    x = bell(x, rate, 3250, .9, -2.2)
    # The score pedal feeds the amp. Smooth its transitions rather than
    # hard-clipping each voice before it reaches the common input.
    active = pedal.any()
    if drive or active:
        boost = 23 * (drive / 100) ** 2
        if active:
            stepped = ndimage.uniform_filter1d(pedal, 5, mode="nearest")
            # More travel in the useful clean-to-crunch part of the control.
            boost += expand(stepped * (53. - 17. * stepped), len(x), max(1, round(rate / 400)))
        g = gain(boost)
        y = signal.resample_poly(x * g, 2, 1, axis=0)
        bias = .065
        y = np.tanh(y + bias) - np.float32(np.tanh(bias))
        x = signal.resample_poly(y, 1, 2, axis=0)[:len(x)] * (.092 + .908 / g)
    ir = cabinet(rate)
    if ir is not None:
        x = signal.oaconvolve(x, ir[:, None], axes=0)[:len(x)]
    return filt(x, rate, 5800, "lowpass")


def guitar_bus(x, rate, settings, fast, pedal=None):
    """One amp per guitar, after summing the strings. Preserve fast pick attacks."""
    if pedal is not None:
        x = _pickup_amp(x, rate, settings.drive, pedal)
    elif settings.drive:
        x = filt(x, rate, 79)
        x = bell(bell(x, rate, 235, 1.15, -1.95), rate, 425, 1.1, -.8)
        y = signal.resample_poly(x, 2, 1, axis=0)
        y = (np.tanh(y * 14. + .045) - np.float32(np.tanh(.045))) * .1
        wet = settings.drive * .01
        x = x * (1-wet) + wet * signal.resample_poly(y, 1, 2, axis=0)[:len(x)]
        x = bell(x, rate, 1120, 1.05, 1.3)
        x = bell(x, rate, 345, 1.3, -1.35)
        x = filt(x, rate, 6800, "lowpass")
    if settings.tone:
        band = filt(x, rate, (1570, 4240), "bandpass")
        level, step = envelope(band, rate, .044, .07)
        hard = ndimage.uniform_filter1d(np.clip((level + 39) / 8, .15, 1.), 18)
        if fast is not None:
            hard *= 1 - .31 * ndimage.gaussian_filter1d(fast[:len(hard)], 17)
        shaped = bell(x, rate, 2400, .88, settings.tone)
        x += expand(hard, len(x), step) * (shaped - x)
    return compress(x, rate, settings.comp, -24, 1.38, .072, .098, 4.)


@lru_cache(maxsize=16)
def _impulse(rate, guitar, channel):
    rt, delay = (.52, .013) if guitar else (.85, .019)
    rng = np.random.default_rng((202 if guitar else 106) + channel)
    t = np.arange(round(rt * rate), dtype='f') / rate
    env = np.exp((-6.91 / rt) * t) * (1 - np.exp(-t / .016))
    ir = env * rng.standard_normal(len(t), dtype='f')
    ir *= .78 / max(float(np.linalg.norm(ir)), 1.e-8)
    for k in range(8):
        ir[round(rate * rng.uniform(.001, .05))] += (-1)**k * .245 * (1-.06*k)
    return np.pad(ir, (round(rate * delay), 0))


def room(send, rate, guitar=False):
    base = filt(filt(send, rate, 195), rate, 6050 if guitar else 7600, "lowpass")
    return np.column_stack([
        signal.oaconvolve(base, _impulse(rate, guitar, ch), mode="full")[:len(base)]
        for ch in (0, 1)
    ])


def limit_peaks(x, rate):
    """Short look-ahead on both channels. Local peaks cannot turn a whole song down."""
    size = max(1, round(rate / 1000))
    peak = np.max(np.abs(_frames(x, size)), axis=1)
    if peak.max(initial=0.) <= .81:
        return x
    attenuation = np.minimum(1., .81 / np.maximum(peak, 1.e-8))
    held = ndimage.minimum_filter1d(attenuation, 42, origin=10, mode="nearest")
    fast = ndimage.uniform_filter1d(held, 11, mode="nearest")
    slow = ndimage.minimum_filter1d(attenuation, 104, origin=47, mode="nearest")
    slow = ndimage.uniform_filter1d(slow, 48, origin=17, mode="nearest")
    x *= expand(np.minimum(fast, slow), len(x), size)
    return np.clip(x, -.86, .86, out=x)


def master(x, rate, wide=None, presence=None):
    x = filt(x, rate, 26)
    if wide is not None:
        side = (x[:, 0] - x[:, 1]) * .5
        change = bell(bell(side, rate, 231, .8, 2.85), rate, 2650, 1.1, -1.35) - side
        # Sparse verses retain a focused centre. Open up the guitars on dense sections.
        change += side * wide
        x[:, 0] += change
        x[:, 1] -= change
    x = bell(bell(x, rate, 142, 1.12, 1.85), rate, 327, 1.19, -1.2)
    x = bell(x, rate, 6100, .73, 1.37)
    if presence is not None:
        # Bring lyrics through a busy arrangement without brightening the instrumental solos.
        lift = bell(bell(x, rate, 1080, 1., -.95), rate, 5900, .57, 4.9)
        x += (lift - x) * presence[:, None]
    x = compress(x, rate, 44, -20, 1.55, .115, .2, 4.2)
    x = compress(x, rate, 27, -16.5, .32, .034, .094, 2.5)
    return limit_peaks(x * .83, rate)

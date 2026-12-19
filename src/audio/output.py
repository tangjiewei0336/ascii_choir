"""Play mono or stereo on the output device clock, including during underruns."""
from collections.abc import Callable

import numpy as np


def play_samples(audio: np.ndarray, rate: int, should_stop: Callable[[], bool], progress=None):
    """Send stereo blocks without a second full-size buffer. Poll the last confirmed position."""
    import sounddevice as sd

    if should_stop() or not len(audio):
        return
    cursor = audible = 0
    duration = len(audio) / rate

    def output(buffer, frames, timing, status):
        nonlocal cursor, audible
        if should_stop():
            buffer.fill(0)
            raise sd.CallbackAbort
        # The current block will be heard AFTER the already queued samples.
        # Only callbacks can advance this position. A stalled driver cannot
        # turn host clock time into progress or a premature end of the song.
        delay = max(0, timing.outputBufferDacTime - timing.currentTime)
        if not getattr(status, "output_underflow", False):
            audible = max(audible, cursor - round(delay * rate))
        count = min(frames, len(audio) - cursor)
        block = audio[cursor:cursor + count]
        buffer[:count] = block[:, None] if block.ndim == 1 else block
        cursor += count
        if cursor == len(audio):
            buffer[count:].fill(0)
            raise sd.CallbackStop  # PortAudio drains queued samples before becoming inactive.

    stream = sd.OutputStream(channels=2, samplerate=rate, latency="low", dtype="float32", callback=output)
    try:
        stream.start()
        last = -1
        while stream.active and not should_stop():
            confirmed = audible
            if progress and confirmed != last:
                progress(confirmed / rate, duration, "playing")
                last = confirmed
            sd.sleep(16)
        if should_stop():
            stream.abort()
        elif cursor < len(audio):
            raise RuntimeError("音频设备提前停止了播放。")
        elif progress:
            progress(duration, duration, "playing")
    finally:
        stream.close()

"""Background work for a frozen mixer draft. Workers never touch Tk."""
from dataclasses import dataclass
from queue import SimpleQueue

from src.audio.audition import play_excerpt, render_measure
from src.audio.spectrum import analyze, reference


@dataclass(frozen=True)
class Preview:
    address: tuple[int, int]
    only: int | None = None
    neighbors: bool = True
    listen: bool = True
    whole: bool = False
    path: str = ""
    offset: float = 0.
    check_voice: bool = False


def preview_mix(player, score, request: Preview, out: SimpleQueue):
    def cancelled():
        return player._stop_requested

    def progress(_at, _total, phase, status=None):
        if status and phase != "playing":
            out.put(("progress", status))

    try:
        if request.check_voice:
            from src.voice.vocal_check import check_part
            out.put(("voice", check_part(score, request.only, cancelled)))
            return
        if request.whole:
            player.set_progress_callback(progress)
            # An unsaved draft has no matching document cache key.
            result = player.render_audio("", parsed=score, cache=False)
            if result is None:
                raise InterruptedError
            samples, start = result[0], 0.
        else:
            clip = render_measure(player, score, request.address, request.only, request.neighbors)
            samples, start = clip.audio, clip.start
            if request.listen and not cancelled():
                out.put(("playing", bool(clip.live)))
                play_excerpt(player, clip)
            if clip.live:
                out.put(("live", None))
                return
        if cancelled():
            return
        current = analyze(samples, player.sample_rate, cancelled)
        out.put(("mix", current))
        if request.path:
            begin = start + request.offset
            if begin < 0:
                raise ValueError("对齐后的起点在参考音频之前，请调整偏移。")
            target = reference(request.path, begin, current.seconds, cancelled)
            out.put(("target", target))
    except InterruptedError:
        pass
    except Exception as error:
        out.put(("error", str(error)))
    finally:
        player.set_progress_callback(None)
        out.put(("done", cancelled()))

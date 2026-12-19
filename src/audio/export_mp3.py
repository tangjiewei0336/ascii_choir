"""
音频文件导出，保留声道布局。优先使用 libsndfile 内置的 MP3 编码器。
"""
import numpy as np
from pathlib import Path
from typing import Tuple


def export_wav(audio: np.ndarray, sample_rate: int, path: str | Path) -> str:
    import soundfile as sf

    sf.write(str(path), audio, sample_rate, format="WAV", subtype="PCM_24")
    return str(path)


def export_audio_to_mp3(
    audio: np.ndarray,
    sample_rate: int,
    path: str | Path,
) -> Tuple[str, bool]:
    """
    将 float32 单声道或立体声音频导出为 MP3（或 WAV 回退）。
    返回 (实际保存路径, 是否为 MP3)。
    """
    path = Path(path)
    mp3_path = path.with_suffix(".mp3")

    import soundfile as sf
    if "MP3" in sf.available_formats():
        sf.write(str(mp3_path), audio, sample_rate, format="MP3")
        return str(mp3_path), True

    # float32 [-1, 1] -> int16
    audio_int16 = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    raw = audio_int16.tobytes()

    try:
        from pydub import AudioSegment

        seg = AudioSegment(
            data=raw,
            sample_width=2,
            frame_rate=sample_rate,
            channels=1 if audio.ndim == 1 else audio.shape[1],
        )
        seg.export(str(mp3_path), format="mp3")
        return str(mp3_path), True
    except Exception:
        wav_path = path.with_suffix(".wav")
        return export_wav(audio, sample_rate, wav_path), False

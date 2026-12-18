"""重音 Teto 单独音合成。保留辅音，按原音的基频标记对元音做同步叠加。"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import struct
import unicodedata

import numpy as np
import soundfile as sf

from src.core.lyrics import japanese_pronunciation
from src.voice import teto_bank
from src.voice.teto_bank import TetoError


# 官方单独音包里的 WAV 均为 44.1 kHz 单声道。时间参数统一用采样点。
_RATE = 44100
_ROMAJI = {
    prefix + vowel: kana
    for prefix, row in zip(
        ("", "k", "g", "s", "z", "t", "d", "n", "h", "b", "p", "m", "r"),
        ("あいうえお", "かきくけこ", "がぎぐげご", "さしすせそ", "ざじずぜぞ",
         "たちつてと", "だぢづでど", "なにぬねの", "はひふへほ", "ばびぶべぼ",
         "ぱぴぷぺぽ", "まみむめも", "らりるれろ"),
    )
    for vowel, kana in zip("aiueo", row)
}
_ROMAJI.update({
    prefix + vowel: kana + tail
    for prefix, kana in zip(
        ("ky", "gy", "sh", "sy", "j", "zy", "ch", "ty", "ny", "hy", "by", "py", "my", "ry"),
        "きぎししじじちちにひびぴみり",
    )
    for vowel, tail in zip("aueo", "ゃゅぇょ")
})
_ROMAJI.update({
    "shi": "し", "ji": "じ", "chi": "ち", "tsu": "つ", "fu": "ふ",
    "ya": "や", "yu": "ゆ", "yo": "よ", "wa": "わ", "wo": "を", "n": "ん",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "wi": "うぃ", "we": "うぇ", "ye": "いぇ", "nn": "ん",
    "va": "ゔぁ", "vi": "ゔぃ", "ve": "ゔぇ", "vo": "ゔぉ",
    "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
})


def _kana(text: str) -> str:
    s = unicodedata.normalize("NFKC", text.strip()).lower()
    s = japanese_pronunciation(s)[0]
    s = _ROMAJI.get(s, s)
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def vowel(text: str) -> str:
    """取跨段延音的韵母，复合假名由最后一个小假名决定。"""
    last = _kana(text)[-1]
    for v, row in zip("あいうえお", ("あかがさざただなはばぱまやらわぁゃ",
                                   "いきぎしじちぢにひびぴみりぃ",
                                   "うくぐすずつづぬふぶぷむゆるぅゅ",
                                   "えけげせぜてでねへべぺめれぇ",
                                   "おこごそぞとどのほぼぽもよろをぉょ")):
        if last in row:
            return v
    return text


@dataclass(frozen=True)
class _Oto:
    wav: Path
    offset: int
    fixed: int
    cutoff: int
    preutterance: int
    overlap: int


@lru_cache(maxsize=2)
def _aliases(root: Path, version: str) -> dict[str, _Oto]:
    aliases = {}
    for line in (root / "oto.ini").read_text(encoding="cp932").splitlines():
        if not line or " " in line:  # 排除带前缀的连音别名
            continue
        name, params = line.split("=")
        alias, *times = params.split(",")
        if name != Path(name).name or not name.endswith(".wav"):
            raise ValueError("oto.ini")
        oto = _Oto(root / name, *(round(float(t) * _RATE / 1000) for t in times))
        # カ、ガ 等另有特殊发音，普通片假名使用对应平假名的原音。
        if alias == _kana(alias) or _kana(alias) not in aliases:
            aliases[_kana(alias)] = oto
    return aliases


@lru_cache(maxsize=96)
def _source(oto: _Oto, version: str) -> tuple[np.ndarray, np.ndarray]:
    wav, rate = sf.read(oto.wav, dtype="float32")
    frq = oto.wav.with_name(oto.wav.stem + "_wav.frq").read_bytes()
    if rate != _RATE or wav.ndim != 1 or not frq.startswith(b"FREQ0003"):
        raise ValueError(oto.wav.name)
    # FRQ 头后为 (频率, 振幅) 浮点对。无声音段的占位频率不可用于确定周期。
    hop, mean = struct.unpack_from("<Id", frq, 8)
    f0 = np.frombuffer(frq, dtype="<f8", offset=40)[::2]
    good = (f0 > mean * 0.75) & (f0 < mean * 1.25)
    x = np.arange(len(f0)) * hop - oto.offset
    f0 = np.interp(x, x[good], f0[good])
    wav = wav[oto.offset:len(wav) - oto.cutoff]
    # 积分得到相位，将每个周期对齐到稳定元音区内的强脉冲。
    phase = np.cumsum((f0[:-1] + f0[1:]) * (hop / (2 * rate)))
    peak = oto.fixed + np.argmax(np.abs(wav[oto.fixed:oto.fixed + round(2 * rate / mean)]))
    phase -= np.interp(peak, x[1:], phase)
    marks = np.interp(np.arange(np.ceil(phase[0]), phase[-1]), phase, x[1:])
    return wav, np.rint(marks).astype(int)


def _sing(oto: _Oto, version: str, midi: int, length: int, interval: int) -> np.ndarray:
    """按目标周期放置原音波形窗。固定发音段按原速走，伸缩其后的稳定元音。"""
    wav, marks = _source(oto, version)
    hz = 440 * 2 ** ((midi - 69) / 12)
    period = _RATE / hz
    radius = max(round(_RATE / 310), round(period))
    onset = min(oto.preutterance, length // 2)
    fixed = min(oto.fixed - oto.preutterance, (length - onset) // 2)
    # 长音后半段加入轻微颤音。按浮点采样位置累计，避免逐周期取整造成跑调。
    t = np.arange(int(length / period * 1.02) + 3) / hz
    vibrato = np.clip((t - 0.35) / 0.25, 0, 1) * 0.009 * np.sin(2 * np.pi * 5.3 * t)
    # 连唱时从前一个音的方向轻微滑入，约 60 ms 后稳定在目标音高。
    glide = np.clip(interval * 0.22, -1.2, 1.2) * np.maximum(0, 1 - t / 0.060) ** 2
    periods = period * 2 ** (glide / 12) / (1 + vibrato)
    centers = np.rint(np.cumsum(periods) - periods[0] + onset).astype(int)
    centers = centers[centers < length + radius]
    src = np.interp(centers - onset, [0, fixed, length - onset],
                    [oto.preutterance, oto.fixed, len(wav) - 2 * radius])
    # 就近取整周期，按目标位置叠加 Hann 窗并对重叠权重归一化。
    indices = np.searchsorted((marks[1:] + marks[:-1]) / 2, src)
    window = np.hanning(2 * radius + 1).astype(np.float32)
    out = np.zeros(length + 3 * radius + 1, dtype=np.float32)
    weight = np.zeros_like(out)
    padded = np.pad(wav, radius)
    for dest, center in zip(centers, marks[indices]):
        region = slice(dest, dest + len(window))
        out[region] += padded[center:center + len(window)] * window
        weight[region] += window
    out = (out / np.maximum(weight, 0.1))[radius:radius + length]
    # 清辅音不变调。极短音符压缩起音，保证元音仍能发声。
    blend = min(2 * radius, length - onset)
    out[:onset] = np.interp(np.arange(onset) * oto.preutterance / max(onset, 1),
                            np.arange(oto.preutterance), wav[:oto.preutterance])
    fade = np.linspace(0, 1, blend)
    out[onset:onset + blend] = (out[onset:onset + blend] * fade
                                + wav[oto.preutterance:oto.preutterance + blend] * (1 - fade))
    # 保留每个音内部的动态，减小不同录音之间的响度差异。
    rms = np.sqrt(np.mean(out[onset:] ** 2))
    out *= min(0.17 / max(rms, 1e-5), 0.92 / max(np.max(np.abs(out)), 1e-5))
    return out


def synthesize(notes: list[tuple[float, float, int | None, str, int]], sample_rate: int) -> np.ndarray:
    """使用官方日语 CV 录音本地合成单声部，输入时间单位为秒，休止与空隙保持静音。"""
    version = teto_bank.bank_version()
    duration = max((start + dur for start, dur, *_ in notes), default=0)
    audio = np.zeros(round(duration * _RATE), dtype=np.float32)
    previous_end = previous_start = 0
    previous_midi = None
    try:
        aliases = _aliases(teto_bank.bank_dir(), version)
        for start, dur, midi, lyric, volume in notes:
            if midi is None or not lyric or not volume or _kana(lyric) == "っ":
                continue
            oto = aliases.get(_kana(lyric))
            if oto is None:
                raise TetoError(f"重音 Teto 无法演唱「{lyric}」。请用 / 分隔日语假名或罗马音，例如 て/と 或 te/to。")
            if not 24 <= midi <= 108:
                raise TetoError(f"重音 Teto 音高超出范围（MIDI {midi}），请调整八度。")
            begin, end = round(start * _RATE), round((start + dur) * _RATE)
            if end <= begin:
                continue
            # 只向相邻的前音借时，不侵占休止。先行发声使辅音后的元音落在拍上。
            lead = 0
            if previous_end == begin and previous_midi is not None:
                lead = min(oto.preutterance, (begin - previous_start) // 3, end - begin)
            at = begin - lead
            if lead:
                # 负重叠的爆破音需稍早收尾，避免直接截断前音产生咔嗒声。
                stop = max(previous_start, at + min(lead, oto.overlap))
                fade_at = max(previous_start, min(at, stop - round(_RATE * 0.012)))
                audio[fade_at:stop] *= np.linspace(1, 0, stop - fade_at)
                audio[stop:begin] = 0
            interval = midi - previous_midi if lead else 0
            tone = _sing(oto, version, midi, end - at, interval)
            attack = min(len(tone) // 4, max(88, min(lead, oto.overlap)))
            release = min(len(tone) // 4, 530)
            tone[:attack] *= np.linspace(0, 1, attack)
            if release:
                tone[-release:] *= np.linspace(1, 0, release)
            audio[at:end] += tone * (volume / 100)
            previous_start, previous_end = begin, end
            previous_midi = midi
    except (OSError, ValueError, TypeError, struct.error, sf.LibsndfileError) as exc:
        raise TetoError("重音 Teto 原音或频率表无法读取，请在「音色 → 重音 Teto」重新安装声库。") from exc

    if sample_rate != _RATE and len(audio):
        positions = np.arange(round(duration * sample_rate)) * (_RATE / sample_rate)
        audio = np.interp(positions, np.arange(len(audio)), audio).astype(np.float32)
    return audio

"""为 Synthesizer V Studio 1 的编辑器和插件生成同一种歌声工程。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from src.voice.lyrics_synth import VoiceTrack


VOICE_DATABASES = {"sv:teto": ("Kasane Teto", "104"), "sv:gumi": ("GUMI AI", "101")}
_BPM = 120
_BLICK_PER_SECOND = 705_600_000 * _BPM // 60
_PARAMETERS = ("pitchDelta", "vibratoEnv", "loudness", "tension", "breathiness", "voicing", "gender", "toneShift")


def track_name(track: VoiceTrack) -> str:
    """分轨文件和导入提示使用与谱面一致的声部编号。"""
    position = f" · M{track.melody}" if track.melody else ""
    return f"{VOICE_DATABASES[track.voice][0]} · {track.part}{position}"


def find_renders(project: Path, tracks: list[VoiceTrack]) -> list[Path]:
    """只接收工程导出后写入且能按工程名和轨名唯一匹配的分轨。"""
    def words(text):
        return re.findall(r"[^\W_]+", text.casefold())

    since = project.stat().st_mtime_ns
    prefix = words(project.stem)
    if not prefix:
        return []
    candidates = {}
    for path in project.parent.iterdir():
        if path.suffix.lower() != ".wav" or path.is_symlink():
            continue
        name = words(path.stem)
        if name[:len(prefix)] != prefix or not path.is_file() or path.stat().st_mtime_ns <= since:
            continue
        candidates[path] = name[len(prefix):]
    result = []
    for tr in tracks:
        suffix = words(track_name(tr))
        matches = [p for p, name in candidates.items()
                   if name == suffix or (name and name[0].isdigit() and name[1:] == suffix)]
        if len(matches) != 1:
            return []
        result.append(matches[0])
    return result


def _notes(track: VoiceTrack, lead_seconds: float) -> list[dict]:
    """将已经过变速调度的绝对时间转换为 blick，休止保留为空隙。"""
    notes = []
    for start, duration, midi, lyric, _ in sorted(track.notes, key=lambda n: n[0]):
        if midi is None or duration <= 0 or not lyric.strip():
            continue
        if not 0 <= midi <= 127:
            raise ValueError(f"{track_name(track)} 的 MIDI 音高 {midi} 超出范围。")
        # 分别舍入起止位置，防止三连音等分数拍的时长误差不断累积。
        onset = max(0, round((start + lead_seconds) * _BLICK_PER_SECOND))
        end = round((start + duration + lead_seconds) * _BLICK_PER_SECOND)
        if notes:
            previous = notes[-1]
            if onset <= previous["onset"]:
                raise ValueError(f"{track_name(track)} 有同时起唱的音符，请拆分声部。")
            previous["duration"] = min(previous["duration"], onset - previous["onset"])
        notes.append({
            "onset": onset, "duration": max(1, end - onset), "pitch": midi,
            "lyrics": lyric, "phonemes": "", "detune": 0, "attributes": {},
        })
    return notes


def _take() -> dict:
    return {"activeTakeId": 0, "takes": [{"id": 0, "expr": 0.0, "liked": False}]}


def make_project(tracks: list[VoiceTrack], *, lead_seconds: float = 0.0) -> dict:
    """创建曲首可留预滚的 SVP。音量由 ASCII Choir 在混音时应用。"""
    if lead_seconds < 0:
        raise ValueError("Synthesizer V 的预留时间不能为负数。")
    output = []
    for track in tracks:
        if track.voice not in VOICE_DATABASES:
            continue
        notes = _notes(track, lead_seconds)
        if not notes:
            continue
        singer, version = VOICE_DATABASES[track.voice]
        group_id = str(uuid4())
        output.append({
            "name": track_name(track),
            "dispColor": "ffcf4864" if track.voice == "sv:teto" else "ff7db235",
            "dispOrder": len(output),
            "renderEnabled": True,
            "mixer": {"gainDecibel": 0.0, "pan": 0.0, "mute": False, "solo": False, "display": True},
            "mainGroup": {
                "name": "main", "uuid": group_id, "notes": notes, "vocalModes": {},
                "parameters": {key: {"mode": "cubic", "points": []} for key in _PARAMETERS},
            },
            "mainRef": {
                "groupID": group_id, "blickAbsoluteBegin": 0, "blickAbsoluteEnd": -1,
                "blickOffset": 0, "pitchOffset": 0, "isInstrumental": False,
                "systemPitchDelta": {"mode": "cubic", "points": []},
                "database": {
                    "name": singer, "version": version, "language": "japanese", "phoneset": "romaji",
                    "languageOverride": "", "phonesetOverride": "", "backendType": "SVR2AI",
                },
                "dictionary": "",
                "voice": {"vocalModeInherited": True, "vocalModePreset": "", "vocalModeParams": {}},
                "pitchTakes": _take(), "timbreTakes": _take(),
            },
            "groups": [],
        })
    if not output:
        raise ValueError(r"没有可导出的 Synthesizer V 音符。请为旋律添加 \lyrics{あ}{0}{sv:teto} 或指定 sv:gumi。")
    return {
        "version": 153,
        "time": {
            "meter": [{"index": 0, "numerator": 4, "denominator": 4}],
            "tempo": [{"position": 0, "bpm": float(_BPM)}],
        },
        "library": [], "tracks": output,
        "renderConfig": {
            "destination": "", "filename": "ASCII Choir", "numChannels": 1,
            "aspirationFormat": "noAspiration", "bitDepth": 16, "sampleRate": 44100,
            "exportMixDown": True, "exportPitch": False,
        },
    }


def score_tracks(text: str, base_dir: str | None) -> list[VoiceTrack]:
    """只收集 Synthesizer V 人声。伴奏和篇章间 TTS 留在 ASCII Choir。"""
    return _score_and_tracks(text, base_dir)[1]


def _score_and_tracks(text, base_dir):
    from src.core.preprocessor import expand_imports
    from src.core.scheduler import schedule_segments
    from src.core.validator import parse
    from src.voice.lyrics_synth import collect_synthv_tracks

    score = parse(expand_imports(text, Path(base_dir) if base_dir else None))
    return score, collect_synthv_tracks(score, schedule_segments(score))


def export_score(text: str, base_dir: str | None, path: Path, *, expressive=True) -> list[VoiceTrack]:
    """将编辑器的渲染选项预设为在工程目录生成独立人声分轨。"""
    from src.core.mix import track_roles
    from src.voice.expression import phrasing, project_parameters

    score, tracks = _score_and_tracks(text, base_dir)
    project = make_project(tracks)
    if expressive:
        peers = track_roles(score).get("vocal", [])
        for track, group in zip(tracks, project["tracks"], strict=True):
            mix = score.mix.resolve(track.part, "vocal", peers)
            controls = project_parameters(phrasing(track.notes, mix), _BLICK_PER_SECOND)
            group["mainGroup"]["parameters"].update(controls)
    project["renderConfig"].update(
        destination=str(path.resolve().parent), filename=path.stem, exportMixDown=False,
    )
    data = json.dumps(project, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.write_bytes(data + b"\0")
    return tracks

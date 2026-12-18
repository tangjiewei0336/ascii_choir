"""Synthesizer V 工程生成和分轨导出。无需插件或已安装的声库。"""
import json
from pathlib import Path
from uuid import UUID

import pytest

from src.core.validator import validate
from src.voice.lyrics_synth import VoiceTrack
from src.voice.synthv_project import VOICE_DATABASES, export_score, make_project, score_tracks, track_name


BEAT = 705_600_000


def test_project_retains_gaps_and_raw_gains():
    tracks = [
        VoiceTrack(1, "sv:teto", [(0, 0.5, 60, "あ", 25), (0.5, 0.5, None, "", 60), (1, 1, 67, "お", 85)]),
        VoiceTrack(2, "sv:gumi", [(1, 1, 64, "う", 0)]),
    ]
    project = make_project(tracks, lead_seconds=0.25)
    assert project["time"]["tempo"] == [{"position": 0, "bpm": 120}]
    assert project["renderConfig"]["exportMixDown"] is True
    teto, gumi = project["tracks"]
    assert teto["name"] == "Kasane Teto · 1"
    assert gumi["name"] == "GUMI AI · 2"
    for index, tr in enumerate(project["tracks"]):
        assert tr["dispOrder"] == index
        assert tr["name"] == track_name(tracks[index])
        db = tr["mainRef"]["database"]
        assert (db["name"], db["version"]) == VOICE_DATABASES[tracks[index].voice]
        assert db["language"] == "japanese"
        assert db["phoneset"] == "romaji"
        assert db["backendType"] == "SVR2AI"
        assert UUID(tr["mainGroup"]["uuid"]) == UUID(tr["mainRef"]["groupID"])
        assert tr["mixer"]["gainDecibel"] == 0
        assert not tr["mainGroup"]["parameters"]["loudness"]["points"]
    assert teto["mainGroup"]["uuid"] != gumi["mainGroup"]["uuid"]
    assert [(n["onset"], n["duration"], n["pitch"], n["lyrics"]) for n in teto["mainGroup"]["notes"]] == [
        (BEAT // 2, BEAT, 60, "あ"), (5 * BEAT // 2, 2 * BEAT, 67, "お"),
    ]
    assert gumi["mainGroup"]["notes"][0]["onset"] == 5 * BEAT // 2


def test_fractional_durations_and_overlap():
    tr = VoiceTrack(0, "sv:gumi", [
        (1 / 3, 1 / 6, 64, "み", 70),
        (0, 0.2, 60, "ど", 70),
        (1 / 6, 1 / 6, 62, "れ", 70),
    ])
    notes = make_project([tr])["tracks"][0]["mainGroup"]["notes"]
    assert [(n["onset"], n["duration"]) for n in notes] == [(i * BEAT // 3, BEAT // 3) for i in range(3)]
    tr.notes.append((0, 1, 65, "ふぁ", 70))
    with pytest.raises(ValueError, match="拆分声部"):
        make_project([tr])


def test_export_expands_import_and_keeps_tempo_changes(tmp_path):
    (tmp_path / "part.choir").write_text(r"""\bpm{120}
\lyrics{あ/い}{0}{sv:teto}
\lyrics{う}{1}{teto}
\lyrics{え}{2}{5}
& |1---|
& |3---|
& |5---|

\bpm{60}
& |0 2- 0|""", encoding="utf-8")
    source = r"\import{part.choir}"
    path = tmp_path / "合唱.svp"
    export_score(source, str(tmp_path), path)
    data = path.read_bytes()
    assert data.endswith(b"\0")
    project = json.loads(data[:-1].decode("utf-8"))
    config = project["renderConfig"]
    assert config["destination"] == str(tmp_path.resolve())
    assert config["filename"] == path.stem
    assert config["exportMixDown"] is False
    track, = project["tracks"]
    assert track["name"] == "Kasane Teto · 0"
    assert track["mainRef"]["database"] == {
        "name": "Kasane Teto", "version": "104", "language": "japanese",
        "phoneset": "romaji", "languageOverride": "", "phonesetOverride": "", "backendType": "SVR2AI",
    }
    assert [(n["onset"], n["duration"], n["lyrics"]) for n in track["mainGroup"]["notes"]] == [
        (0, BEAT * 4, "あ"), (BEAT * 6, BEAT * 4, "い"),
    ]


def test_export_no_synthv_notes_leaves_file_alone(tmp_path):
    path = tmp_path / "existing.svp"
    path.write_bytes(b"original")
    with pytest.raises(ValueError, match="sv:teto"):
        export_score("\\lyrics{え}{0}{teto}\n& |1---|", None, path)
    assert path.read_bytes() == b"original"


def test_synthv_duet_example():
    path = Path(__file__).resolve().parents[1] / "workspaces" / "示例" / "SynthV合唱.choir"
    score = path.read_text(encoding="utf-8")
    assert validate(score)[1] == []
    tracks = score_tracks(score, str(path.parent))
    assert [t.voice for t in tracks] == ["sv:teto", "sv:gumi"]
    teto, gumi = [t["mainGroup"]["notes"] for t in make_project(tracks)["tracks"]]
    assert len(teto) == len(gumi) == 20
    assert teto[0]["onset"] == 0
    assert gumi[0]["onset"] == 8 * BEAT
    assert teto[7]["onset"] == gumi[7]["onset"] == 16 * BEAT

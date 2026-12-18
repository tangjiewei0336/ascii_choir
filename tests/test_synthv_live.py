"""Tests for the public desktop script's local data exchange."""
import json
import os

import pytest

from src.voice import synthv_live as live
from src.voice.lyrics_synth import VoiceTrack
from src.voice.synthv import SynthVError


@pytest.fixture
def preview(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "_config_dir", lambda: tmp_path)
    monkeypatch.setattr(live, "_script_dir", lambda: tmp_path)
    return live.install()


def test_install_preserves_existing_files(preview, tmp_path):
    project = json.loads(preview.read_bytes().rstrip(b"\0"))
    tracks = project["tracks"]
    assert [t["name"] for t in tracks] == [
        "AC1 Kasane Teto", "AC2 GUMI AI", "AC3 Kasane Teto", "AC4 GUMI AI",
    ]
    assert all(t["mainGroup"]["notes"] == [] for t in tracks)
    assert all(t["mainRef"]["database"]["backendType"] == "SVR2AI" for t in tracks)
    assert all(t["mainRef"]["database"]["phoneset"] == "romaji" for t in tracks)
    script = tmp_path / "ASCII Choir Live.lua"
    assert json.dumps(preview.resolve().as_posix(), ensure_ascii=False) in script.read_text(encoding="utf8")
    preview.write_bytes(b"user-edited")
    live.install()
    assert preview.read_bytes() == b"user-edited"
    script.write_bytes(b"unrelated file")
    with pytest.raises(SynthVError, match="同名"):
        live.install()
    assert script.read_bytes() == b"unrelated file"


def _legacy_template(preview):
    data = json.loads(preview.read_bytes()[:-1])
    for track in data["tracks"]:
        track["mainRef"]["database"].update(phoneset="xsampa", backendType="SVR2")
    return json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\0"


def test_upgrade_exact_old_template_retains_ids_and_is_idempotent(preview):
    current = preview.read_bytes()
    legacy = _legacy_template(preview)
    assert current != legacy
    preview.write_bytes(legacy)
    live.install()
    assert preview.read_bytes() == current
    before = preview.stat().st_mtime_ns
    live.install()
    assert preview.stat().st_mtime_ns == before
    assert not list(preview.parent.glob("*.tmp"))


@pytest.mark.parametrize("change", [
    lambda b: b.replace(b'"notes": []', b'"notes": [{"pitch": 60}]', 1),
    lambda b: b.replace(b'"pan": 0.0', b'"pan": 0.1', 1),
    lambda b: b.replace(b'"language": "japanese"', b'"language": "mandarin"', 1),
    lambda b: b.replace(b'"backendType": "SVR2"', b'"backendType": "SVR2AI"', 1),
    lambda b: b.replace(b'"name": "AC1', b'"name": "XX1', 1),
    lambda b: b.replace(b'"groupID": "', b'"groupID": "0', 1),
    lambda b: b.replace(b'"uuid": "', b'"uuid": "z', 1),
    lambda b: b.replace(b'": ', b'":'),
    lambda b: b.rstrip(b"\0"),
    lambda b: b + b"\0",
])
def test_never_replace_an_edited_or_resaved_old_template(preview, change):
    legacy = _legacy_template(preview)
    edited = change(legacy)
    assert edited != legacy
    preview.write_bytes(edited)
    live.install()
    assert preview.read_bytes() == edited


def test_failed_atomic_upgrade_leaves_legacy_intact(preview, monkeypatch):
    previous = _legacy_template(preview)
    preview.write_bytes(previous)

    def fail_replace(*_args):
        raise PermissionError("in use")

    monkeypatch.setattr(type(preview), "replace", fail_replace)
    with pytest.raises(PermissionError, match="in use"):
        live.install()
    assert preview.read_bytes() == previous
    assert not list(preview.parent.glob("*.tmp"))


def test_note_data_uses_slots_preroll_and_gain():
    gumi = VoiceTrack(1, "sv:gumi", [(1, 1, 64, "お", 100)])
    teto = VoiceTrack(0, "sv:teto", [(0, 1, 60, "そ", 50), (1, 1, 62, "ら", 0)])
    data = live._request("id", [gumi, teto, teto], 2)
    assert data.splitlines() == [
        "PLAY id 2000", "2\t2822400000\t1411200000\t64\t0\tお",
        "1\t1411200000\t1411200000\t60\t-602\tそ",
        "3\t1411200000\t1411200000\t60\t-602\tそ", "END",
    ]
    with pytest.raises(SynthVError, match="两个声部"):
        live._request("id", [teto] * 3, 1)


def test_stale_and_incomplete_messages(preview):
    status = preview.parent / "status.txt"
    for line in ("AC1", "AC1 - PLAYING 0", "AC1 - ERROR 0 OK", "AC1 - OFFLINE 0 OK"):
        status.write_text(line)
        assert not live.connected()
    status.write_text("AC1 - IDLE 0 OK")
    assert live.connected()
    os.utime(status, (100, 100))
    assert not live.connected()
    with pytest.raises(SynthVError, match="未收到"):
        live.play([], 1)


def test_status_handshake_and_cancellation(preview, monkeypatch):
    status, req = preview.parent / "status.txt", preview.parent / "request.txt"
    status.write_text("AC1 - IDLE 0 OK")
    def respond(delay):
        token = req.read_text().split()[1]
        status.write_text(f"AC1 {token} PLAYING 28 OK")
    monkeypatch.setattr(live.time, "sleep", respond)
    session = live.play([], 1)
    assert session.position() == 0.028
    session.stop()
    assert req.read_text() == f"STOP {session.token}\n"
    req.write_text("PLAY other 1000\n")
    session.stop()
    assert req.read_text() == "PLAY other 1000\n"
    cancelled = iter([False, True])
    with pytest.raises(InterruptedError):
        live.play([], 1, should_stop=lambda: next(cancelled))
    assert req.read_text().startswith("STOP ")


def test_no_response_expires_quickly(preview, monkeypatch):
    (preview.parent / "status.txt").write_text("AC1 - IDLE 0 OK")
    now = iter([0, 0, 9])
    monkeypatch.setattr(live.time, "monotonic", lambda: next(now))
    with pytest.raises(SynthVError, match="未收到"):
        live.play([], 1)
    assert (preview.parent / "request.txt").read_text().startswith("STOP ")


@pytest.mark.parametrize("mode", ["starts", "stalls", "cancel", "disconnected"])
def test_editor_buffering_uses_matching_heartbeat(preview, monkeypatch, mode):
    status, req = preview.parent / "status.txt", preview.parent / "request.txt"
    status.write_text("AC1 - IDLE 0 OK")
    now = 0
    messages = []

    def tick(_):
        nonlocal now
        now += 1
        token = req.read_text().split()[1]
        if mode == "disconnected" and now > 3:
            token = "other"
        position = 20 if mode == "starts" and now == 13 else -1000
        status.write_text(f"AC1 {token} PLAYING {position} OK")

    monkeypatch.setattr(live.time, "monotonic", lambda: now)
    monkeypatch.setattr(live.time, "sleep", tick)
    if mode == "starts":
        session = live.play([], 36, on_status=messages.append)
        assert session.position() == 0.02 and now == 13
        assert any("12 秒" in msg for msg in messages)
        session.stop()
    elif mode == "cancel":
        with pytest.raises(InterruptedError):
            live.play([], 36, should_stop=lambda: now >= 10)
        assert now == 10
    elif mode == "disconnected":
        with pytest.raises(SynthVError, match="未收到"):
            live.play([], 36)
        assert now == 3 + live._REPLY_TIMEOUT
    else:
        with pytest.raises(SynthVError, match="仍未起唱"):
            live.play([], 36)
        assert now == live._PREROLL_LIMIT
    assert req.read_text().startswith("STOP ")

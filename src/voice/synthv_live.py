"""Local transport for a user-started Synthesizer V Studio 1 Lua preview session.

Only exchanges data in the dedicated project directory. No executable paths,
audio capture, plug-in state, or edits to the user's songs are involved.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import time
from uuid import uuid4

from src.audio.audio_cache import _config_dir
from src.voice.synthv import SynthVError
from src.voice.synthv_project import VOICE_DATABASES, make_project

_PROJECT = "ASCII Choir Live.svp"
_WAV_PROJECT = "ASCII Choir WAV.svp"
_V1_SCRIPT_SHA256 = "c7f892a6c23d2277053bb057fee7984e93a6cd230d44240aad8ea791b9eeaad4"
_V2_SCRIPT_SHA256 = "1b2a45467790e900190da27d7aa0c7d9c4f6997d251fdec606944693484c2413"
_TRACKS = ("sv:teto", "sv:gumi", "sv:teto", "sv:gumi")
_STALE = 3.0
_REPLY_TIMEOUT = 8.0
_PREROLL_LIMIT = 90.0
_LOST = "未收到编辑器的回应。请在专用试听工程中重新运行 ASCII Choir Live 脚本。"


def directory() -> Path:
    return _config_dir() / "synthv-live"


def _script_dir() -> Path:
    for documents in (Path.home() / "Documents", Path.home() / "OneDrive" / "Documents"):
        scripts = documents / "Dreamtonics" / "Synthesizer V Studio" / "scripts"
        if scripts.is_dir():
            return scripts
    raise SynthVError("未找到 Synthesizer V Studio 1 的脚本目录，请先启动桌面编辑器。")


def _template(group_ids: list[str] | None = None, *, destination: Path | None = None) -> bytes:
    from src.voice.lyrics_synth import VoiceTrack

    placeholder = [VoiceTrack(i, voice, [(0, 1, 60, "あ", 60)]) for i, voice in enumerate(_TRACKS)]
    project = make_project(placeholder)
    if destination is not None:
        project["renderConfig"].update(destination=str(destination), filename="Choir", exportMixDown=False)
    for i, track in enumerate(project["tracks"], 1):
        track["name"] = f"AC{i} {track['mainRef']['database']['name']}"
        track["mainGroup"]["notes"] = []
        if group_ids is not None:
            track["mainGroup"]["uuid"] = track["mainRef"]["groupID"] = group_ids[i - 1]
    return json.dumps(project, ensure_ascii=False).encode("utf-8") + b"\0"


def _upgrade_empty_template(project: Path) -> None:
    """Upgrade only a byte-exact original template, retaining all four group IDs."""
    if project.is_symlink() or not project.is_file() or project.stat().st_size > 16384:
        return
    previous = project.read_bytes()
    ids = re.findall(
        rb'"uuid": "([a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12})"', previous
    )
    if len(ids) != len(_TRACKS) or len(set(ids)) != len(ids):
        return
    updated = _template([uid.decode("ascii") for uid in ids])
    original = updated.replace(b'"phoneset": "romaji"', b'"phoneset": "xsampa"').replace(
        b'"backendType": "SVR2AI"', b'"backendType": "SVR2"',
    )
    if previous != original:
        return
    # Never truncate an open document. Recheck before the atomic replacement
    # in case the editor saved a user change during setup.
    temp = project.with_suffix(f".{uuid4().hex}.tmp")
    stream = temp.open("xb")
    try:
        with stream:
            stream.write(updated)
        if not project.is_symlink() and project.read_bytes() == previous:
            temp.replace(project)
    finally:
        temp.unlink(missing_ok=True)


def install() -> Path:
    """Install the menu script and a fresh, empty template, preserving existing data."""
    folder = directory().resolve()
    script = _script_dir() / "ASCII Choir Live.lua"
    source = Path(__file__).with_name("synthv_live.lua").read_text(encoding="utf-8")
    location = json.dumps((folder / _PROJECT).as_posix(), ensure_ascii=False)
    payload = source.replace("__PROJECT__", location)
    if script.exists():
        old = script.read_text(encoding="utf-8")
        if old != payload:
            # Only replace an exact earlier release installed for this profile.
            normalized = old.replace(location, "__PROJECT__")
            if (script.is_symlink() or location not in old or
                    hashlib.sha256(normalized.encode()).hexdigest() not in {_V1_SCRIPT_SHA256, _V2_SCRIPT_SHA256}):
                raise SynthVError(f"已有不同的同名脚本，已保留原文件。请先将它移出脚本目录。\n{script}")
            temp = script.with_suffix(f".{uuid4().hex}.tmp")
            try:
                temp.write_text(payload, encoding="utf-8", newline="\n")
                if script.read_text(encoding="utf-8") != old:
                    raise SynthVError("脚本已被修改，请重新检查。")
                temp.replace(script)
            finally:
                temp.unlink(missing_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    project = folder / _PROJECT
    if not project.exists():
        with project.open("xb") as out:
            out.write(_template())
    else:
        _upgrade_empty_template(project)
    destination = folder / "wav"
    destination.mkdir(exist_ok=True)
    wav_project = folder / _WAV_PROJECT
    if not wav_project.exists():
        with wav_project.open("xb") as out:
            out.write(_template(destination=destination))
    if not script.exists():
        with script.open("x", encoding="utf-8", newline="\n") as out:
            out.write(payload)
    return project


def _status(*, wav=False):
    """Ignore truncated reads while Lua updates the status file."""
    path = directory() / "status.txt"
    try:
        if abs(time.time() - path.stat().st_mtime) <= _STALE:
            fields = path.read_text(encoding="ascii").split()
            if not fields:
                # Lua truncates status.txt before writing. Avoid selecting the
                # offline backend on the very frame that updates the heartbeat.
                time.sleep(0.002)
                fields = path.read_text(encoding="ascii").split()
            versions = {"AC2"} if wav else {"AC1", "AC2"}
            if len(fields) == 5 and fields[0] in versions and fields[4] == "OK":
                return fields[1], fields[2], int(fields[3]) / 1000
    except (ValueError, OSError):
        pass
    return None


def connected() -> bool:
    state = _status()
    return state is not None and state[1] in {"IDLE", "PREPARING", "PLAYING", "STOPPED", "READY"}


def wav_connected() -> bool:
    state = _status(wav=True)
    return state is not None and state[1] in {"IDLE", "STOPPED", "READY"}


def _send(data: str) -> None:
    folder = directory()
    temp = folder / (uuid4().hex + ".tmp")
    try:
        temp.write_text(data, encoding="utf-8", newline="\n")
        for attempt in range(4):
            try:
                temp.replace(folder / "request.txt")
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.01)
    except OSError as exc:
        raise SynthVError("无法向桌面编辑器发送简谱。") from exc
    finally:
        temp.unlink(missing_ok=True)


def _slots(tracks):
    available = list(_TRACKS)
    for tr in tracks:
        if tr.voice not in available:
            raise SynthVError("桌面试听目前每位歌手支持两个声部。更多声部请使用分轨渲染。")
        slot = available.index(tr.voice)
        available[slot] = None
        yield slot + 1, tr


def _request(token, tracks, seconds, *, wav=False):
    """A data-only format. One tab-delimited row per note, times in blicks."""
    if not 0 < seconds <= 7200:
        raise SynthVError("桌面试听支持两小时以内的曲目。")
    lines = [f"{'WAV' if wav else 'PLAY'} {token} {round(seconds * 1000)}"]
    for slot, tr in _slots(tracks):
        audible = [n for n in tr.notes if n[2] is not None and n[1] > 0 and n[3].strip()]
        if not audible:
            continue
        notes = make_project([tr], lead_seconds=0.0 if wav else 1.0)["tracks"][0]["mainGroup"]["notes"]
        for note, original in zip(notes, sorted(audible, key=lambda n: n[0]), strict=True):
            # The local mixer applies the score's per-note gain exactly once.
            gain = 100 if wav else original[4]
            if gain <= 0:
                continue
            lyric = " ".join(note["lyrics"].split())
            if not lyric or "\0" in lyric or len(lyric.encode("utf-8")) > 1024:
                raise SynthVError("桌面试听遇到无效或过长的音节。")
            db = round(max(-48, min(12, 20 * math.log10(gain / 100))), 2)
            fields = [slot, note["onset"], note["duration"], note["pitch"], round(db * 100), lyric]
            lines.append("\t".join(map(str, fields)))
    if len(lines) > 10001:
        raise SynthVError("桌面试听最多支持 10000 个音符，请选择较短的区间。")
    return "\n".join(lines) + "\nEND\n"


def _load_timeout(request: str) -> float:
    # Studio 1 runs addNote on its UI thread. In particular the older AC2
    # script cannot send a heartbeat until all notes/parameters are installed.
    notes = request.count("\n") - 2
    return min(180.0, max(_REPLY_TIMEOUT, notes * 0.07))


class Session:
    def __init__(self, token):
        self.token = token
        self._last_seen = time.monotonic()
        self._position = 0.0

    def position(self) -> float:
        state = _status()
        if state and state[0] != self.token:
            return -1
        if state:
            _, phase, pos = state
            if phase == "ERROR":
                raise SynthVError("脚本拒绝了试听请求，请检查专用工程是否被改动。")
            if phase == "STOPPED":
                return -1
            if pos != self._position:
                self._last_seen = time.monotonic()
                self._position = pos
        if time.monotonic() - self._last_seen > _STALE:
            raise SynthVError(_LOST)
        return self._position

    def owns_request(self) -> bool:
        try:
            with (directory() / "request.txt").open("rb") as file:
                header = file.readline(128)
            return header.startswith((f"PLAY {self.token} ".encode(), f"WAV {self.token} ".encode()))
        except OSError:
            return False

    def stop(self):
        # Never stop a newer preview in another application instance.
        try:
            if self.owns_request():
                _send(f"STOP {self.token}\n")
        except (OSError, SynthVError):
            pass


def _wav_path(slot: int) -> Path:
    name = VOICE_DATABASES[_TRACKS[slot - 1]][0].replace(" ", "_")
    return directory() / "wav" / f"Choir_AC{slot}_{name}.wav"


def _snapshot(paths):
    sizes = {}
    for path in paths:
        if path.is_file() and not path.is_symlink():
            stat = path.stat()
            sizes[path] = (stat.st_size, stat.st_mtime_ns)
    return sizes


def receive_wav(tracks, stop, on_status) -> None:
    """Send dry notes, then receive this request's completed Studio WAVs in score order."""
    from src.voice.synthv import import_stems
    from src.utils.i18n import _

    if not tracks:
        raise SynthVError(_("请先在简谱中指定 sv:teto 或 sv:gumi。"))
    if not wav_connected():
        raise SynthVError(_("请打开 ASCII Choir WAV.svp，重新扫描脚本并运行 ASCII Choir Live。"))
    duration = max(st + dur for track in tracks for st, dur, key, *_ in track.notes if key is not None)
    paths = [_wav_path(slot) for slot, _track in _slots(tracks)]
    all_paths = [_wav_path(i) for i in range(1, len(_TRACKS) + 1)]
    initial = _snapshot(all_paths)
    token = uuid4().hex
    session = Session(token)
    if stop.is_set():
        return
    request = _request(token, tracks, duration, wav=True)
    _send(request)
    try:
        started = time.monotonic()
        deadline = started + _load_timeout(request)
        last_loading = 0
        ready = False
        previous = None
        retries = 0

        def check():
            if stop.is_set():
                raise InterruptedError
            if not session.owns_request() or _snapshot(all_paths) != snapshot:
                raise SynthVError(_("渲染文件或请求已变更，请重试。"))

        while not stop.is_set():
            state = _status(wav=True)
            now = time.monotonic()
            if state and state[0] == token and state[1] == "READY":
                if not ready:
                    ready = True
                    ready_since = now
                    last_report = 0
                    on_status(_("请在 SV 的「渲染」面板点「导出为文件」，完成后会自动播放。"))
                deadline = now + 30
                snapshot = _snapshot(all_paths)
                changed = [p for p in paths if p in snapshot and snapshot[p] != initial.get(p)]
                count = sum(snapshot[p][0] > 44 for p in changed)
                if now - ready_since >= last_report + 15:
                    last_report = int(now - ready_since)
                    message = (
                        _("SV 正在渲染 · {n}/{total} 轨已有音频 · 已等待 {sec} 秒")
                        if changed else
                        _("已收到 {n}/{total} 轨 · 等待 {sec} 秒。请在 SV 点「导出为文件」，保留默认轨名和目录。")
                    )
                    on_status(message.format(
                        n=count, total=len(paths), sec=last_report))
                if snapshot != previous:
                    retries = 0
                if count == len(paths):
                    # Studio writes each WAV in place. Require stable sizes and
                    # timestamps before reading and committing the whole take.
                    if snapshot == previous:
                        try:
                            check()
                            import_stems(tracks, paths, before_commit=check)
                        except InterruptedError:
                            return
                        except SynthVError:
                            if retries >= 3 or not session.owns_request():
                                raise
                            retries += 1
                            stop.wait(0.6)
                            continue
                        # Keep the original WAVs, including any empty fourth
                        # track, outside Studio's next export target.
                        destination = directory() / "wav" / token
                        try:
                            destination.mkdir()
                            for p, stamp in snapshot.items():
                                if stamp != initial.get(p) and _snapshot([p]).get(p) == stamp:
                                    p.rename(destination / p.name)
                        except OSError:
                            pass  # Local copy is complete even if Studio still holds the files.
                        return
                previous = snapshot
            elif state and (ready or state[0] == token):
                raise SynthVError(_LOST)
            elif now >= deadline:
                raise SynthVError(_LOST)
            elif not ready and now - started >= last_loading + 3:
                last_loading = int(now - started)
                on_status(_("正在向 SV 写入 {n} 个音符 · 已等待 {sec} 秒").format(
                    n=request.count("\n") - 2, sec=last_loading))
            stop.wait(0.6 if ready else 0.1)
    finally:
        session.stop()


def play(tracks, duration_seconds: float, should_stop=None, on_status=None) -> Session:
    """Wait for acknowledgement, then for the editor to finish buffering."""
    if not connected():
        raise SynthVError(_LOST)
    if should_stop and should_stop():
        raise InterruptedError
    token = uuid4().hex
    session = Session(token)
    if on_status:
        on_status("正在等待 Synthesizer V 桌面试听…")
    request = _request(token, tracks, duration_seconds)
    _send(request)
    try:
        started = time.monotonic()
        reply_deadline = started + _load_timeout(request)
        last_report = -1
        while True:
            if should_stop and should_stop():
                raise InterruptedError
            now = time.monotonic()
            if now >= reply_deadline:
                raise SynthVError(_LOST)
            state = _status()
            if state and state[0] == token:
                if state[1] == "PLAYING" and state[2] >= 0:
                    session._last_seen = time.monotonic()
                    session._position = state[2]
                    return session
                if state[1] in {"ERROR", "STOPPED"}:
                    raise SynthVError("桌面试听未开始，请检查专用工程、歌手和播放设备。")
                # Studio may hold its playhead at -1s for many seconds while
                # synthesizing. Only a fresh reply to this request buys time.
                if state[1] in {"PREPARING", "PLAYING"}:
                    reply_deadline = now + _REPLY_TIMEOUT
                    seconds = int(now - started)
                    if on_status and seconds != last_report:
                        last_report = seconds
                        on_status(f"Synthesizer V 正在准备 {len(tracks)} 条人声轨 · 已等待 {seconds} 秒")
            if now - started >= _PREROLL_LIMIT:
                raise SynthVError("编辑器已接收音符，但等待 90 秒后仍未起唱。请检查音频设备，或用 A-B 区间分段试听。")
            time.sleep(0.02)
    except Exception:
        session.stop()
        raise

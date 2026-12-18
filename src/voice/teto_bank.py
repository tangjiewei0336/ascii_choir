"""安装并定位官方重音 Teto UTAU 日语单独音。声库仅保存在用户目录。"""
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from typing import Optional
import unicodedata
from urllib.request import urlopen
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from src.audio.audio_cache import _config_dir

HOMEPAGE = "https://kasaneteto.jp/utau/"
GUIDELINES = "https://kasaneteto.jp/guideline/voice.html"
_URL = "https://kasaneteto.jp/assets/download/utau/TETO-tandoku-100619.zip"
_MAX_ZIP = 16 * 1024 * 1024  # 官方原包约 11.3 MiB
_ZIP_SHA256 = "1959236f0ac9afdc0896c8830d6d921015c06ae9ea39d3ed2e7685d282c3ca37"
_CV_SHA256 = "5b804083f68ce54b3e192761e63e3e362144a254de84f2728235b0736fbb6477"
_LIBRARY = "重音テト音声ライブラリー"
_CV = "重音テト単独音"
_DOCS = ("character.txt", "readme.txt", "使用許諾条件.txt", "teto.bmp")
_SAMPLE = re.compile(r"oto\.ini|_[ぁ-ゖァ-ヺ]+(?:\.wav|_wav\.frq)")


class TetoError(RuntimeError):
    """安装或合成重音 Teto 时发生可向用户展示的错误。"""


class TetoBankNotInstalled(TetoError):
    """尚未安装可用的单独音库。"""


def _root() -> Path:
    return _config_dir() / "voicebanks" / "teto"


def bank_dir() -> Path:
    folder = _root() / _CV
    if not all((folder / name).is_file() for name in ("oto.ini", "_あ.wav", "_あ_wav.frq")):
        raise TetoBankNotInstalled("重音 Teto 声库未安装或不完整，请在「音色 → 重音 Teto」中安装。")
    return folder


def is_installed() -> bool:
    try:
        bank_dir()
    except TetoBankNotInstalled:
        return False
    return True


def bank_version() -> str:
    """每次重新安装均使用新建的单独音目录，避免复用旧歌声。"""
    return str(bank_dir().stat().st_mtime_ns)


def _read_zip(source: Optional[Path]) -> bytes:
    if source is not None:
        with source.open("rb") as f:
            return f.read(_MAX_ZIP)
    try:
        with urlopen(_URL, timeout=30) as response:
            return response.read(_MAX_ZIP)
    except (OSError, HTTPException) as exc:
        raise TetoError(f"下载重音 Teto 声库失败，可从 {HOMEPAGE} 下载单独音 ZIP 后导入。\n{exc}") from exc


def _unpack(data: bytes, dest: Path) -> None:
    if sha256(data).hexdigest() != _ZIP_SHA256:
        raise TetoError("重音 Teto ZIP 校验失败，请使用官方原始单独音包 TETO-tandoku-100619.zip。")
    with ZipFile(BytesIO(data)) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            # 老式 UTAU ZIP 未标记 UTF-8，Python 3.10 按 CP437 读入日文文件名。
            name = entry.orig_filename
            if not entry.flag_bits & 0x800:
                name = name.encode("cp437").decode("cp932")
            rel = name.removeprefix(f"{_LIBRARY}/")
            if rel in _DOCS or rel == "install.txt":
                target = dest / rel
            elif rel.startswith(f"{_CV}/") and _SAMPLE.fullmatch(rel[len(_CV) + 1:]):
                target = dest / rel
            else:
                continue  # 不解压额外音源和白名单以外的路径
            target.write_bytes(archive.read(entry))


def _copy_folder(source: Path, dest: Path) -> None:
    source = source.resolve()
    for cv in (source / _LIBRARY / _CV, source / _CV, source):
        if (cv / "oto.ini").is_file() and cv.resolve().is_relative_to(source):
            break
    else:
        raise TetoError("未找到重音 Teto 日语单独音目录。若日文文件名乱码，请直接导入官方 ZIP。")
    for item in cv.iterdir():
        name = unicodedata.normalize("NFC", item.name)
        if _SAMPLE.fullmatch(name) and not item.is_symlink() and item.is_file():
            shutil.copyfile(item, dest / _CV / name)
    docs = cv.parent if cv.name == _CV else cv
    for name in _DOCS:
        item = docs / name
        if not item.is_symlink() and item.is_file():
            shutil.copyfile(item, dest / name)
    install_txt = (source if cv == source / _LIBRARY / _CV else docs) / "install.txt"
    if not install_txt.is_symlink() and install_txt.is_file():
        shutil.copyfile(install_txt, dest / "install.txt")


def _verify(folder: Path) -> None:
    """按 NFC 文件名排序，校验单独音 oto.ini、142 对 WAV 与 FRQ 的完整内容。"""
    digest = sha256()
    for file in sorted(folder.iterdir(), key=lambda f: unicodedata.normalize("NFC", f.name)):
        digest.update(unicodedata.normalize("NFC", file.name).encode("utf-8"))
        digest.update(sha256(file.read_bytes()).digest())
    if digest.hexdigest() != _CV_SHA256:
        raise TetoError("重音 Teto 单独音文件缺失或已更改，请导入完整的官方原始 ZIP。")


def install(source: Optional[Path] = None) -> None:
    """从官网、官方原始 ZIP 或已解压的日语目录安装。仅校验通过后替换旧库。"""
    root = _root()
    try:
        root.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".teto-", dir=root.parent) as temp:
            stage = Path(temp) / "new"
            (stage / _CV).mkdir(parents=True)
            if source is not None and source.is_dir():
                _copy_folder(source, stage)
            else:
                _unpack(_read_zip(source), stage)
            _verify(stage / _CV)

            # 备份独立于临时目录，即使 Windows 文件被占用、回滚失败也能保留原库。
            backup = root.with_name(f".teto-old-{uuid4().hex}")
            if root.exists():
                if root.resolve() != root.parent.resolve() / root.name or not (root / _CV).is_dir():
                    raise TetoError(f"安装目录已被其他文件占用，请检查 {root}")
                root.rename(backup)
            try:
                stage.rename(root)
            except OSError:
                if backup.exists():
                    backup.rename(root)
                raise
            if backup.exists() and backup.resolve().parent == root.parent.resolve():
                shutil.rmtree(backup, ignore_errors=True)
    except (OSError, BadZipFile, UnicodeError) as exc:
        raise TetoError(f"重音 Teto 声库安装失败，请检查文件和目录权限。\n{exc}") from exc

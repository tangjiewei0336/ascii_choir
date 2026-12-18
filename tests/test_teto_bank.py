"""离线测试。所有文件都是临时占位数据，无需下载或安装声库。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from src.voice import teto_bank as bank


_FILES = {"oto.ini": b"config", "_あ.wav": b"wave", "_あ_wav.frq": b"pitch"}


def _fake_zip() -> bytes:
    """用等长文件名替换，模拟未设置 UTF-8 标志的 CP932 ZIP。"""
    stream = BytesIO()
    files = {f"重音テト音声ライブラリー/重音テト単独音/{k}": v for k, v in _FILES.items()}
    files["install.txt"] = b"setup"
    files["重音テト音声ライブラリー/使用許諾条件.txt"] = b"license"
    files["重音テト音声ライブラリー/重音テト単独音/../../escape.wav"] = b"ignore"
    replacements = {}
    with ZipFile(stream, "w") as archive:
        for index, (name, data) in enumerate(files.items()):
            encoded = name.encode("cp932")
            placeholder = str(index).ljust(len(encoded), "_")
            replacements[placeholder.encode()] = encoded
            archive.writestr(placeholder, data)
    data = stream.getvalue()
    for placeholder, encoded in replacements.items():
        data = data.replace(placeholder, encoded)
    return data


class TetoBankTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.data = _fake_zip()
        self.zip_path = self.base / "bank.zip"
        self.zip_path.write_bytes(self.data)
        digest = sha256()
        for name, data in sorted(_FILES.items()):
            digest.update(name.encode())
            digest.update(sha256(data).digest())
        for mock in (
            patch.object(bank, "_config_dir", return_value=self.base / "config"),
            patch.object(bank, "_ZIP_SHA256", sha256(self.data).hexdigest()),
            patch.object(bank, "_CV_SHA256", digest.hexdigest()),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    @patch.object(bank, "urlopen", side_effect=TimeoutError)
    def test_missing_and_offline(self, request):
        self.assertFalse(bank.is_installed())
        with self.assertRaisesRegex(bank.TetoBankNotInstalled, "音色 → 重音 Teto"):
            bank.bank_dir()
        request.assert_not_called()
        with self.assertRaisesRegex(bank.TetoError, "下载"):
            bank.install()
        self.assertGreater(request.call_args.kwargs["timeout"], 0)
        self.assertFalse(bank.is_installed())

    def test_download_cp932_zip_and_import_extracted_folder(self):
        with patch.object(bank, "urlopen", return_value=BytesIO(self.data)):
            bank.install()
        self.assertTrue(bank.is_installed())
        cv = bank.bank_dir()
        self.assertEqual({f.name: f.read_bytes() for f in cv.iterdir()}, _FILES)
        self.assertEqual((cv.parent / "使用許諾条件.txt").read_bytes(), b"license")
        self.assertFalse(list(self.base.rglob("escape.wav")))
        with patch.object(bank, "urlopen") as request:
            bank.install(cv.parent)
            bank.install(cv)
            request.assert_not_called()
        self.assertEqual((cv.parent / "install.txt").read_bytes(), b"setup")
        self.assertEqual((cv.parent / "使用許諾条件.txt").read_bytes(), b"license")
        self.assertTrue(bank.bank_version())

    def test_bad_zip_or_incomplete_folder_keeps_previous_installation(self):
        bank.install(self.zip_path)
        version = bank.bank_version()
        self.zip_path.write_bytes(b"wrong checksum")
        source = self.base / "partial"
        source.mkdir()
        (source / "oto.ini").write_bytes(b"other")
        for path in (self.zip_path, source):
            with self.assertRaises(bank.TetoError):
                bank.install(path)
            self.assertEqual(bank.bank_version(), version)
            self.assertEqual((bank.bank_dir() / "oto.ini").read_bytes(), b"config")

    def test_locked_destination_rolls_back(self):
        bank.install(self.zip_path)
        version = bank.bank_version()
        rename = Path.rename

        def fail_publish(path, target):
            if path.name == "new":
                raise PermissionError("busy")
            return rename(path, target)

        with patch.object(Path, "rename", fail_publish):
            with self.assertRaises(bank.TetoError):
                bank.install(self.zip_path)
        self.assertEqual(bank.bank_version(), version)

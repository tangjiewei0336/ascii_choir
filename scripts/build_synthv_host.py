"""Build the optional Windows x64 Synthesizer V host with MSVC.

For offline builds, pass --pluginterfaces PATH to a local checkout of
steinbergmedia/vst3_pluginterfaces at the revision below.
"""
import argparse
import hashlib
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "build" / "synthv"
REVISION = "4f547e8e102b47de4a8b8aaf343c73b700786372"
URL = f"https://codeload.github.com/steinbergmedia/vst3_pluginterfaces/zip/{REVISION}"
SHA256 = "6c7ee5e567e9c84f22a5bd037bbd58e3dc922e985e4ab27b583e7dacaef51409"


def headers(work: Path, local: Path | None) -> Path:
    if local is None:
        with urlopen(URL, timeout=60) as response:
            data = response.read(2 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise RuntimeError("VST3 pluginterfaces archive checksum mismatch")
        with ZipFile(BytesIO(data)) as sdk:
            sdk.extractall(work)
        (work / f"vst3_pluginterfaces-{REVISION}").rename(work / "pluginterfaces")
        return work / "pluginterfaces"

    local = local.resolve()
    if not (local / "vst" / "ivstaudioprocessor.h").is_file() or not (local / "LICENSE.txt").is_file():
        raise RuntimeError("--pluginterfaces must point to the VST3 pluginterfaces directory")
    if (local / ".git").exists():
        revision = subprocess.check_output(["git", "-C", local, "rev-parse", "HEAD"], text=True).strip()
        if revision != REVISION:
            raise RuntimeError(f"Expected pluginterfaces commit {REVISION}, got {revision}")
    if local.name != "pluginterfaces":
        return shutil.copytree(local, work / "pluginterfaces", ignore=shutil.ignore_patterns(".git"))
    return local


def msvc_environment() -> dict[str, str]:
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    installation = subprocess.check_output([
        vswhere, "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-property", "installationPath", "-utf8",
    ], encoding="utf-8").strip()
    if not installation:
        raise RuntimeError("Install Visual Studio Build Tools with the C++ x64 compiler and Windows SDK")
    # Only the fixed environment setup command goes through cmd. Paths used for
    # compilation are passed as individual arguments to cl.exe, never to a shell.
    cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
    env = subprocess.check_output(
        [cmd, "/d", "/v:off", "/u", "/s", "/c", "vcvars64.bat >nul && set"],
        cwd=Path(installation) / "VC/Auxiliary/Build", encoding="utf-16-le",
    )
    return {k.upper(): v for line in env.splitlines() if "=" in line and not line.startswith("=")
            for k, v in [line.split("=", 1)]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pluginterfaces", type=Path, help="offline VST3 pluginterfaces directory")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("the Synthesizer V host requires Windows x64")

    env = msvc_environment()
    compiler = Path(env["VCTOOLSINSTALLDIR"]) / "bin/Hostx64/x64/cl.exe"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT) as tmp:
        work = Path(tmp)
        sdk = headers(work, args.pluginterfaces)
        subprocess.run([
            compiler, "/nologo", "/EHsc", "/std:c++17", "/utf-8", "/O2", "/MT",
            "/I", sdk.parent, ROOT / "native/synthv_host.cpp", "user32.lib", "ole32.lib",
        ], cwd=work, env=env, check=True)
        shutil.copyfile(sdk / "LICENSE.txt", OUTPUT / "LICENSE.vst3_pluginterfaces.txt")
        (work / "synthv_host.exe").replace(OUTPUT / "synthv_host.exe")
    print(f"Built {OUTPUT / 'synthv_host.exe'}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Builds the installation program for Windows, on Linux.

    python packaging/windows/build.py [--work FOLDER] [--output FOLDER]

Needs Python 3.14 with pip, and the packages nsis and gcc-mingw-w64-x86-64. Everything else is
downloaded once into the work folder and compared with the checksums in this folder.
"""

from __future__ import annotations

import argparse
import hashlib
import py_compile
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
PYTHON = ("https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
          "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964")
FFMPEG = ("https://github.com/GyanD/codexffmpeg/releases/download/8.1.2/ffmpeg-8.1.2-essentials_build.zip",
          "db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec")
PYTHON_DLL = "python314.dll"
MINGW = "x86_64-w64-mingw32-"

# Of Qt we use five modules; the package has everything.
QT_MODULES = ("Core", "Gui", "Widgets", "Network", "Svg")
QT_PLUGINS = ("platforms/qwindows.dll", "imageformats/qico.dll")
# Parts of packages that never run here.
NOT_NEEDED = ("pythonwin", "Pythonwin", "pywin32_system32/__pycache__", "win32/Demos", "win32/test", "win32/scripts",
              "win32com/demos", "win32com/test", "win32com/HTML", "win32comext/*/demos", "win32comext/*/test",
              "isapi", "adodbapi", "PyWin32.chm", "bin", "*/tests", "PySide6/*.exe")


def run(*command: object) -> None:
    subprocess.run([str(part) for part in command], check=True)


def download(url: str, checksum: str, folder: Path) -> Path:
    file = folder / url.rsplit("/", 1)[1]
    if not file.exists():
        print("Downloading", url)
        part = file.with_suffix(".part")
        with urllib.request.urlopen(url) as source, open(part, "wb") as target:
            shutil.copyfileobj(source, target)
        part.rename(file)
    found = hashlib.sha256(file.read_bytes()).hexdigest()
    if found != checksum:
        sys.exit(f"{file} is not the expected file: its checksum is {found}")
    return file


def empty(folder: Path) -> Path:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    return folder


def add_python(app: Path, work: Path) -> Path:
    python, wheels = app / "python", work / "wheels"
    with zipfile.ZipFile(download(*PYTHON, work)) as archive:
        archive.extractall(python)
    (python / PYTHON_DLL.replace(".dll", "._pth")).write_text(
        "python314.zip\n.\nLib\\site-packages\n..\nimport site\n", encoding="ascii")
    for name in ("python.exe", "pythonw.exe", "python.cat"):         # our own programs take their place
        (python / name).unlink(missing_ok=True)
    run(sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check", "--no-deps",
        "--require-hashes", "--only-binary", ":all:", "--platform", "win_amd64", "--python-version", "3.14",
        "--implementation", "cp", "--dest", wheels, "--requirement", HERE / "requirements.txt")
    packages = python / "Lib" / "site-packages"
    # Exactly the pinned files, whatever else is still in the folder from another day.
    wanted = set(re.findall(r"sha256:([0-9a-f]{64})", (HERE / "requirements.txt").read_text(encoding="utf-8")))
    for wheel in sorted(wheels.glob("*.whl")):
        if hashlib.sha256(wheel.read_bytes()).hexdigest() in wanted:
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(packages)
    for data in packages.glob("*.data"):                             # where pip would have put these
        for kind in ("purelib", "platlib"):
            if (data / kind).is_dir():
                shutil.copytree(data / kind, packages, dirs_exist_ok=True)
        shutil.rmtree(data)
    return packages


def remove_unneeded(packages: Path) -> None:
    for pattern in NOT_NEEDED:
        for path in packages.glob(pattern):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    qt = packages / "PySide6"
    keep = {f"Qt6{name}.dll" for name in QT_MODULES} | {f"Qt{name}.pyd" for name in QT_MODULES}
    for path in qt.iterdir():
        if path.is_dir():
            if path.name != "plugins":
                shutil.rmtree(path)
        elif (path.name.startswith("Qt") and path.name not in keep or path.name.startswith(("opengl32sw", "pyside6qml"))
              or path.suffix in (".pyi", ".lib", ".typed", ".qmltypes")):
            path.unlink()
    for path in (qt / "plugins").rglob("*"):
        if path.is_file() and path.relative_to(qt / "plugins").as_posix() not in QT_PLUGINS:
            path.unlink()
    for path in sorted(packages.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def compile_python(app: Path) -> None:
    """The program folder is read-only for the service: prepared now, Python starts faster for ever."""
    if sys.version_info[:2] != (3, 14):
        sys.exit("This needs Python 3.14, the same as the one that is packed.")
    for source in app.rglob("*.py"):
        name = source.relative_to(app).as_posix()
        try:
            py_compile.compile(str(source), dfile=name, doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        except py_compile.PyCompileError:
            print("Not compiled:", name)                             # templates and the like


def add_ffmpeg(app: Path, work: Path) -> None:
    (app / "ffmpeg").mkdir()
    with zipfile.ZipFile(download(*FFMPEG, work)) as archive:
        for entry in archive.namelist():
            name = entry.rsplit("/", 1)[-1]
            target = {"ffmpeg.exe": "ffmpeg/ffmpeg.exe", "ffprobe.exe": "ffmpeg/ffprobe.exe",
                      "LICENSE": "licences/FFmpeg-GPL-3.0.txt", "README.txt": "licences/FFmpeg-build.txt"}.get(name)
            if target:
                (app / target).write_bytes(archive.read(entry))


def add_ourselves(app: Path) -> None:
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(PROJECT / "comedylocal", app / "comedylocal", ignore=skip)
    shutil.copytree(PROJECT / "assets", app / "assets", ignore=skip)
    shutil.copy(PROJECT / "LICENSE", app / "licences" / "ComedyLocal-MIT.txt")
    shutil.copy(HERE / "THIRD-PARTY.txt", app / "licences")


def add_programs(app: Path, build: Path, version: str) -> None:
    for name in ("launcher.c", "launcher.rc", "launcher.manifest"):
        shutil.copy(HERE / name, build)
    shutil.copy(PROJECT / "comedylocal" / "desktop" / "images" / "app.ico", build)
    numbers = ",".join([*version.split("."), "0"])
    for name, module, description, more in (
        ("ComedyLocal", "app", "ComedyLocal", []),
        ("ComedyLocalService", "service", "ComedyLocal service", ["-DSERVICE"]),
    ):
        resource = build / f"{name}.o"
        (build / "names.h").write_text(
            f'#define VERSION_NUMBERS {numbers}\n#define VERSION_TEXT "{version}"\n'
            f'#define DESCRIPTION "{description}"\n#define FILE_NAME "{name}.exe"\n', encoding="ascii")
        run(MINGW + "windres", f"-I{build}", build / "launcher.rc", resource)
        run(MINGW + "gcc", "-municode", "-mwindows", "-O2", "-s", "-Wall", "-Wextra", "-D_WIN32_WINNT=0x0A00",
            f'-DMODULE=L"comedylocal.desktop.{module}"', f'-DPYTHON_DLL=L"{PYTHON_DLL}"', *more,
            "-Wl,--dynamicbase,--nxcompat,--high-entropy-va", build / "launcher.c", resource,
            "-lshell32", "-o", app / f"{name}.exe")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work", type=Path, default=PROJECT / "build" / "windows", help="downloads and parts")
    parser.add_argument("--output", type=Path, default=PROJECT / "dist", help="where the result goes")
    parser.add_argument("--no-installer", action="store_true", help="stop when the program folder is complete")
    parser.add_argument("--quick", action="store_true", help="for tests: a larger file, ready much sooner")
    options = parser.parse_args()
    work = options.work.resolve()
    version = re.search(r'__version__ = "([\d.]+)"',
                        (PROJECT / "comedylocal" / "__init__.py").read_text(encoding="utf-8"))[1]
    work.mkdir(parents=True, exist_ok=True)
    options.output.mkdir(parents=True, exist_ok=True)
    app, build = empty(work / "app"), empty(work / "build")
    (app / "licences").mkdir()
    remove_unneeded(add_python(app, work))
    add_ffmpeg(app, work)
    add_ourselves(app)
    add_programs(app, build, version)
    compile_python(app)
    size = sum(file.stat().st_size for file in app.rglob("*") if file.is_file())
    print(f"Program folder: {size / 1e6:.0f} MB")
    if options.no_installer:
        return
    result = options.output.resolve() / f"ComedyLocal-Setup-{version}.exe"
    run("makensis", "-V2", "-INPUTCHARSET", "UTF8", f"-DVERSION={version}", f"-DSOURCE={app}", f"-DOUTPUT={result}",
        f"-DSIZE_KB={size // 1024}", *(["-DQUICK"] if options.quick else []), HERE / "installer.nsi")
    print(f"{result}: {result.stat().st_size / 1e6:.0f} MB, SHA-256 "
          f"{hashlib.sha256(result.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()

"""Build the packaging spike from pinned dev assets; never copy model weights."""

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

from tools.bundle_version import write_version
from tools.extension_files import (
    bundled_model_findings,
    copy_bundled_models,
    extension_model_files,
)
from tools.helper_programs import ReadyMadePinsError, load_ready_made_programs
from tools.stage_microsoft_runtime import find_redist
from tools.stage_microsoft_runtime import stage as stage_crt

ROOT = Path(__file__).resolve().parents[1]


def make_icon() -> None:
    """Export the existing original Qt waveform drawing as a PNG-backed ICO."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtWidgets import QApplication

    from dusty.app.theme import application_icon

    app = QApplication.instance() or QApplication([])
    icon = application_icon()
    images = []
    for size in (16, 32, 64):
        png = QByteArray()
        buffer = QBuffer(png)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon.pixmap(size, size).save(buffer, "PNG"):
            raise RuntimeError("Icon export failed")
        images.append((size, bytes(png.data())))
    offset = 6 + 16 * len(images)
    header = struct.pack("<HHH", 0, 1, len(images))
    for size, data in images:
        header += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    target = ROOT / "resources/icons/dusty.ico"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(header + b"".join(data for _, data in images))
    del app


def stage(bundle: Path, sources: dict[str, Path] | None = None) -> None:
    pins = tomllib.loads((ROOT / "native/versions.toml").read_text(encoding="utf-8"))
    archive_pins = {
        "cpu": ("whisper-cpu.zip", "whisper_cpu_zip_sha256"),
        "vulkan": ("whisper-vulkan.zip", "whisper_vulkan_zip_sha256"),
        "ffmpeg": ("minimal-ffmpeg.zip", "minimal_ffmpeg_zip_sha256"),
    }
    for folder in ("cpu", "vulkan", "ffmpeg"):
        archive_name, pin_key = archive_pins[folder]
        archive_path = ROOT / "build/downloads" / archive_name
        with archive_path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != pins["engine_release"][pin_key]:
                raise ValueError("Native archive differs from engine-v2 pin")
        target = bundle / "bin" / folder
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive_path) as archive:
            for source in sorted((ROOT / "build/bin" / folder).iterdir()):
                if source.suffix.lower() == ".dll" or source.name in {
                    "whisper-cli.exe",
                    "ffmpeg.exe",
                    "ffprobe.exe",
                    "LICENSE.txt",
                    "buildconf.txt",
                }:
                    if source.read_bytes() != archive.read(source.name):
                        raise ValueError("Native staging file differs from verified archive")
                    shutil.copy2(source, target / source.name)
    for name in ("mingw-w64-runtime.txt", "winpthreads-COPYING.txt"):
        shutil.copy2(ROOT / "packaging/licenses" / name, bundle / "bin/ffmpeg" / name)
    stage_ready_made(bundle, sources=sources)
    shutil.copytree(ROOT / "resources", bundle / "resources", dirs_exist_ok=True)
    manifest = json.loads((bundle / "resources/models.json").read_text(encoding="utf-8"))
    forbidden = {item["file_name"] for group in ("models", "vad") for item in manifest[group]}
    forbidden |= extension_model_files(bundle / "resources")
    if any(path.name in forbidden or path.suffix == ".bin" for path in bundle.rglob("*")):
        raise RuntimeError("Model weights must not be bundled")
    # Extension models the app ships, each checked by its pinned size and SHA-256.
    copy_bundled_models(ROOT / "resources", bundle / "resources", bundle / "licenses")
    if findings := bundled_model_findings(bundle / "resources", bundle / "licenses"):
        raise RuntimeError("; ".join(findings))


def stage_ready_made(
    bundle: Path, built: Path | None = None, sources: dict[str, Path] | None = None
) -> None:
    """Each add-on ready-made program's pinned Windows files, from the folder given for it in
    ``sources`` or else build/bin/<folder>, into bin/<folder> (tools/helper_programs.py);
    none in public Dusty. A program with no Windows pins, a file not its pinned size and
    SHA-256, or a folder given for no such program stops the build."""
    sources = sources or {}
    programs = load_ready_made_programs()
    unknown = sorted(set(sources) - {program.name for program in programs})
    if unknown:
        raise ValueError(f"No ready-made program is named {', '.join(unknown)}")
    for program in programs:
        try:
            files = program.files("win32")
        except ReadyMadePinsError as error:
            raise ValueError(str(error)) from error
        source = sources.get(program.name) or (built or ROOT / "build/bin") / program.folder
        target = bundle / "bin" / program.folder
        for item in files:
            path = source / item.name
            if not path.is_file() or path.stat().st_size != item.size_bytes:
                raise ValueError(f"{program.name}: {item.name} is missing or not its pinned size")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != item.sha256:
                    raise ValueError(f"{program.name}: {item.name} differs from its pin")
        target.mkdir(parents=True, exist_ok=True)
        for item in files:
            shutil.copy2(source / item.name, target / item.name)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--program-files",
        action="append",
        default=[],
        metavar="NAME=FOLDER",
        help="an add-on ready-made program's folder of pinned files (none in public Dusty)",
    )
    args = parser.parse_args(argv)
    sources: dict[str, Path] = {}
    for given in args.program_files:
        name, _, folder = given.partition("=")
        if not name or not folder or name in sources:
            parser.error(f"--program-files needs NAME=FOLDER once per program: {given}")
        sources[name] = Path(folder).resolve()
    write_version(ROOT / "build/packaging/version.txt")
    if not (ROOT / "resources/icons/dusty.ico").is_file():
        make_icon()
    destination = (ROOT / "dist/Dusty").resolve()
    if destination.parent != (ROOT / "dist").resolve() or not destination.is_relative_to(
        ROOT.resolve()
    ):
        raise ValueError("Bundle output must stay inside the repository dist folder")
    if destination.exists():
        raise ValueError("Bundle destination already exists; use a fresh build workspace")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--workpath",
            "build/pyinstaller",
            "--distpath",
            "dist/Dusty",
            "packaging/dusty.spec",
        ],
        cwd=ROOT,
        check=True,
    )
    stage(ROOT / "dist/Dusty", sources)
    stage_crt(
        ROOT / "dist/Dusty", find_redist(), ROOT / "build/packaging/audit/crt-provenance.json"
    )


if __name__ == "__main__":
    main()

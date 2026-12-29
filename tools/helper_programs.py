"""Helper programs of installed add-ons, for the app builds (docs/dev/extensions.md).

Public Dusty has none: without packaging/addons/programs.json every list here
is empty, and the specs, bundle checks, notices and installer build exactly
what Dusty 1.2.0 built. With it, each program is a separate PyInstaller
analysis that the build places next to dusty-fetch:

- Mac: Contents/Helpers/<name>/<name>, its data under Contents/Resources/<name>;
- Windows: <name>/<name>.exe, a console program excluded from Windows Error
  Reporting like the other Dusty programs.

A second kind, a ready-made program, is a fixed set of files that an add-on pins
by size and SHA-256 (its pins file names them per platform). The builds copy them,
unchanged, into the bin folder under the program's own folder, beside the app's own
programs there, and treat them as those are treated. Public Dusty lists none:
without packaging/addons/programs.json, or without its "ready_made" list, there is
nothing to place.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = "packaging/addons/programs.json"
# Top-level module names that belong to add-ons; public Dusty's GUI holds none.
ADDON_MODULES = ("dusty_addons",)
# The app's own folders under bin; a ready-made program never takes one of these names.
OWN_BIN_FOLDERS = frozenset({"cpu", "metal", "vulkan", "ffmpeg", "lifeline"})
# A ready-made program's pins file is an add-on's own file.
READY_MADE_PINS_PREFIX = "packaging/addons/"


@dataclass(frozen=True)
class NoticePackage:
    """A Python package a program bundles, with its pinned license texts (Mac)."""

    key: str
    module: str
    title: str
    license: str
    copyright: str
    url: str
    texts: str
    kind: str


@dataclass(frozen=True)
class StaticRuntime:
    """A compiler runtime that files of a program link statically (Windows).

    The license gate allows its license only for these files, each with exactly
    its SHA-256, and only with this license text in the bundle
    (tools/static_runtimes.py).
    """

    key: str
    license: str
    version: str
    source: str
    copyright: str
    # (path in the program's folder, sha256) of each file that links it.
    files: tuple[tuple[str, str], ...]
    # Its license text, as a path under the bundle's licenses folder, and its SHA-256.
    text: str
    text_sha256: str


@dataclass(frozen=True)
class ReadyMadeNotice:
    """A licence notice for the files of a ready-made program."""

    key: str
    title: str
    license: str
    copyright: str
    url: str
    texts: str
    kind: str


@dataclass(frozen=True)
class ReadyMadeFile:
    """One pinned file of a ready-made program, as it is placed under its folder."""

    name: str
    size_bytes: int
    sha256: str


class ReadyMadePinsError(ValueError):
    pass


@dataclass(frozen=True)
class ReadyMadeProgram:
    """A ready-made program: pinned files placed under bin/<folder>."""

    name: str
    folder: str
    # The repository path of its pins file: {"folder", "platforms": {platform: {"files":
    # {name: {"size_bytes", "sha256"}}}}}.
    pins: str
    licenses: str
    notices: tuple[ReadyMadeNotice, ...]
    # Commands that must exit 0 from the built app: a pinned program's name (".exe"
    # added on Windows) and its arguments, so a broken load path fails the build check.
    smoke: tuple[tuple[str, ...], ...] = ()

    def files(self, platform: str, root: Path | None = None) -> tuple[ReadyMadeFile, ...]:
        """Its pinned files for a platform; an error when none are pinned there."""
        data = json.loads(((root or ROOT) / self.pins).read_text(encoding="utf-8"))
        if data.get("folder") != self.folder:
            raise ReadyMadePinsError(f"{self.pins} pins another folder than {self.folder}")
        found = data.get("platforms", {}).get(platform)
        if not found or not found.get("files"):
            raise ReadyMadePinsError(f"No files of {self.name} are pinned for {platform}")
        files = tuple(
            ReadyMadeFile(name, int(pin["size_bytes"]), str(pin["sha256"]).lower())
            for name, pin in sorted(found["files"].items())
        )
        for item in files:
            if "/" in item.name or "\\" in item.name or item.name in {"", ".", ".."}:
                raise ReadyMadePinsError(f"{self.pins}: {item.name!r} is not a plain file name")
            if len(item.sha256) != 64 or item.size_bytes <= 0:
                raise ReadyMadePinsError(f"{self.pins}: {item.name} has no valid pin")
        return files

    def smoke_commands(self, bin_dir: Path, platform: str) -> tuple[list[str], ...]:
        """Its smoke commands with full file names under bin_dir/<folder>; each program must be
        one of its pinned files for the platform."""
        pinned = {item.name for item in self.files(platform)}
        suffix = ".exe" if platform == "win32" else ""
        commands = []
        for name, *args in self.smoke:
            if name + suffix not in pinned:
                raise ReadyMadePinsError(
                    f"{self.name}: {name + suffix} is not pinned for {platform}"
                )
            commands.append([str(bin_dir / self.folder / (name + suffix)), *args])
        return tuple(commands)


@dataclass(frozen=True)
class Program:
    name: str
    entry: str
    module: str
    # Modules the program's own analysis leaves out, on every platform and on Mac.
    excludes: tuple[str, ...]
    excludes_darwin: tuple[str, ...]
    # Modules the GUI must leave out because only this program uses them.
    gui_excludes: tuple[str, ...]
    # Bundled files PyInstaller collects that the program does not use, per platform.
    drop_binaries: tuple[tuple[str, tuple[str, ...]], ...]
    required_modules: tuple[str, ...]
    forbidden_modules: tuple[str, ...]
    # The macOS version its own libraries need; its folder is left out of the
    # app's minimum, and the add-on gates itself at run time.
    macos_minimum: tuple[int, int, int] | None
    # The smoke test module, run as python -m <check> <built program>.
    check: str
    licenses: str
    notices: tuple[NoticePackage, ...]
    # Windows files in the program's folder whose version resource names
    # Microsoft but which are not Microsoft's runtime, each allowed only with
    # exactly this SHA-256: (path in the program's folder, sha256).
    vendor_pes: tuple[tuple[str, str], ...] = ()
    static_runtimes: tuple[StaticRuntime, ...] = ()

    @property
    def mac_dir(self) -> str:
        return f"Contents/Helpers/{self.name}"

    @property
    def mac_data(self) -> str:
        return f"Contents/Resources/{self.name}"

    @property
    def mac_executable(self) -> str:
        return f"{self.mac_dir}/{self.name}"

    @property
    def windows_executable(self) -> str:
        return f"{self.name}/{self.name}.exe"

    @property
    def group(self) -> str:
        """Its key in the build's analysis.json: <group>_pure, _binaries, _datas, _scripts."""
        return self.name.replace("-", "_")

    def all_excludes(self, platform: str) -> list[str]:
        return [*self.excludes, *(self.excludes_darwin if platform == "darwin" else ())]

    def drops(self, name: str, platform: str) -> bool:
        patterns = dict(self.drop_binaries).get("darwin" if platform == "darwin" else "win32", ())
        return any(fnmatch.fnmatch(name.lower(), pattern.lower()) for pattern in patterns)


def _program(item: dict) -> Program:
    minimum = item.get("macos_minimum")
    return Program(
        name=item["name"],
        entry=item["entry"],
        module=item["module"],
        excludes=tuple(item.get("excludes", ())),
        excludes_darwin=tuple(item.get("excludes_darwin", ())),
        gui_excludes=tuple(item.get("gui_excludes", ())),
        drop_binaries=tuple(
            (key, tuple(value)) for key, value in sorted(item.get("drop_binaries", {}).items())
        ),
        required_modules=tuple(item.get("required_modules", ())),
        forbidden_modules=tuple(item.get("forbidden_modules", ())),
        macos_minimum=(
            tuple(int(part) for part in (minimum + ".0.0").split(".")[:3])  # type: ignore[arg-type]
            if minimum
            else None
        ),
        check=item["check"],
        licenses=item.get("licenses", ""),
        notices=tuple(NoticePackage(**package) for package in item.get("notices", ())),
        vendor_pes=tuple(sorted(item.get("vendor_pes", {}).items())),
        static_runtimes=tuple(
            StaticRuntime(**{**runtime, "files": tuple(sorted(runtime["files"].items()))})
            for runtime in item.get("static_runtimes", ())
        ),
    )


def load_programs(root: Path = ROOT) -> tuple[Program, ...]:
    """The add-on programs to build; none when packaging/addons is not there."""
    path = root / PROGRAMS
    if not path.is_file():
        return ()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"Unknown schema in {PROGRAMS}")
    programs = tuple(_program(item) for item in data["programs"])
    names = [program.name for program in programs]
    if len(set(names)) != len(names) or any(
        name in {"dusty", "dusty-fetch"} or not name.startswith("dusty-") for name in names
    ):
        raise ValueError(f"Invalid program names in {PROGRAMS}")
    keys = [runtime.key for program in programs for runtime in program.static_runtimes]
    if len(set(keys)) != len(keys):
        raise ValueError(f"A static runtime is named twice in {PROGRAMS}")
    return programs


def load_ready_made_programs(root: Path = ROOT) -> tuple[ReadyMadeProgram, ...]:
    """The add-on ready-made programs to place; none without packaging/addons or "ready_made"."""
    path = root / PROGRAMS
    if not path.is_file():
        return ()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"Unknown schema in {PROGRAMS}")
    natives = tuple(
        ReadyMadeProgram(
            name=item["name"],
            folder=item["folder"],
            pins=item["pins"],
            licenses=item.get("licenses", ""),
            notices=tuple(ReadyMadeNotice(**notice) for notice in item.get("notices", ())),
            smoke=tuple(tuple(command) for command in item.get("smoke", ())),
        )
        for item in data.get("ready_made", ())
    )
    names = [item.name for item in natives]
    folders = [item.folder for item in natives]
    helpers = {program.name for program in load_programs(root)}
    if (
        len(set(names)) != len(names)
        or len(set(folders)) != len(folders)
        or any(
            not folder
            or "/" in folder
            or "\\" in folder
            or folder.startswith(".")
            or folder in OWN_BIN_FOLDERS
            or folder in helpers
            for folder in folders
        )
        or any(not item.pins.startswith(READY_MADE_PINS_PREFIX) for item in natives)
        or any(not _valid_smoke(item.smoke) for item in natives)
    ):
        raise ValueError(f"Invalid ready-made programs in {PROGRAMS}")
    return natives


def _valid_smoke(smoke: tuple[tuple[str, ...], ...]) -> bool:
    """At least one command; each a plain program name and string arguments."""
    return bool(smoke) and all(
        command
        and all(isinstance(part, str) for part in command)
        and command[0]
        and not {"/", "\\"} & set(command[0])
        for command in smoke
    )


def addon_module(name: str) -> bool:
    """True for a module that belongs to an add-on."""
    return name.split(".")[0] in ADDON_MODULES


def approved_vendor_pe(relative: str, sha256: str, programs: tuple[Program, ...]) -> bool:
    """A bundle file (path from the bundle, with /) that its program allows by exact hash."""
    for program in programs:
        prefix = program.name + "/"
        if relative.startswith(prefix):
            return dict(program.vendor_pes).get(relative[len(prefix) :]) == sha256
    return False


def gui_module_findings(modules: list[str] | set[str], programs: tuple[Program, ...]) -> list[str]:
    """The GUI never embeds a program's own modules; public Dusty's GUI no add-on at all."""
    findings = []
    excluded = {name for program in programs for name in program.gui_excludes}
    for name in sorted(set(modules)):
        if not programs and addon_module(name):
            findings.append(f"Public GUI embeds add-on module {name}")
        elif any(name == item or name.startswith(item + ".") for item in excluded):
            findings.append(f"GUI embeds helper program module {name}")
    return findings

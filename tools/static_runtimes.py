"""Compiler runtimes that helper program files link statically (Windows).

See "Helper programs in the app builds" in docs/dev/extensions.md.

A program in packaging/addons/programs.json may name such a runtime for files
in its own folder, each by its exact SHA-256, with the runtime's license text,
also by its exact SHA-256. The license gate then allows the runtime's license
for exactly those files. It is never a general license grant: only the runtime
library exceptions below may be allowed this way, and no other file may carry
them.
"""

import hashlib
from collections.abc import Iterable
from pathlib import Path

from tools.helper_programs import Program, StaticRuntime

# GCC's runtime library exception, as for libgcc and libgfortran (PM decision, 2026-11-14).
LICENSES = frozenset({"GPL-3.0-or-later WITH GCC-exception-3.1"})


def declared(programs: Iterable[Program]) -> dict[str, tuple[Program, StaticRuntime]]:
    """Each named runtime by its component key, with the program that names it."""
    return {
        runtime.key: (program, runtime)
        for program in programs
        for runtime in program.static_runtimes
    }


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def approved(bundle: Path, inventory: dict, key: str, programs: Iterable[Program]) -> bool:
    """Exact files, bytes, license and text, even if a changed inventory records new hashes."""
    try:
        found = declared(programs).get(key)
        if found is None:
            return False
        program, runtime = found
        component = inventory["components"][key]
        if (
            runtime.license not in LICENSES
            or component["name"] != key
            or component["license"] != runtime.license
            or component["version"] != runtime.version
            or component.get("linkage") != "static"
        ):
            return False
        expected = {f"{program.name}/{path}": sha for path, sha in runtime.files}
        attributed = {item["path"] for item in inventory["files"] if key in item["components"]}
        if not expected or attributed != set(expected):
            return False
        for name, sha in {**expected, f"licenses/{runtime.text}": runtime.text_sha256}.items():
            path = bundle / name
            if path.is_symlink() or _sha256(path) != sha:
                return False
            recorded = [item for item in inventory["files"] if item["path"] == name]
            if len(recorded) != 1 or recorded[0]["sha256"] != sha:
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def missing(bundle: Path, inventory: dict, programs: Iterable[Program]) -> list[str]:
    """A runtime that a bundled program names must be inventoried, so a changed file fails."""
    return [
        f"{key}: a static runtime its program names is not in the inventory"
        for key, (program, _) in sorted(declared(programs).items())
        if (bundle / program.name).is_dir() and key not in inventory["components"]
    ]

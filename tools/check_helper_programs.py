"""Smoke test the built add-on helper programs; exit nonzero on any finding.

    python -m tools.check_helper_programs --mac-app build/mac-app/Dusty.app
    python -m tools.check_helper_programs --windows-bundle dist/Dusty

Each program in packaging/addons/programs.json (tools/helper_programs.py) is
run through its own check module. On Windows its folder also gets the offline
PE import check. Each ready-made program's smoke commands are run from its folder
in the built bin folder and must exit 0. Public Dusty has none of either, so this
passes at once.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from tools.helper_programs import (
    ROOT,
    ReadyMadePinsError,
    load_programs,
    load_ready_made_programs,
)

# Where the Mac app's bin folder may be (tools/check_macos_bundle.py, BIN_DIRS).
MAC_BIN_DIRS = ("Contents/Helpers/bin", "Contents/Resources/bin")


def run(*args: str) -> int:
    return subprocess.run([sys.executable, *args], cwd=ROOT, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--mac-app", type=Path)
    where.add_argument("--windows-bundle", type=Path)
    args = parser.parse_args(argv)
    programs = load_programs()
    natives = load_ready_made_programs()
    if not programs and not natives:
        print("No helper programs to check")
        return 0
    failed = smoke_ready_made(args.mac_app, args.windows_bundle, natives)
    for program in programs:
        if args.mac_app is not None:
            failed |= run("-m", program.check, str(args.mac_app / program.mac_executable))
            continue
        bundle = args.windows_bundle
        # Its own folder holds no Qt: the pinned platform PEs it has are checked.
        failed |= run(
            "tools/check_pe_imports.py",
            str(bundle / program.name),
            "--output",
            f"build/packaging/audit/offline-pe-{program.name}.json",
            "--present-pins-only",
        )
        failed |= run("-m", program.check, str(bundle / program.windows_executable))
    return 1 if failed else 0


def smoke_ready_made(mac_app: Path | None, bundle: Path | None, natives) -> int:  # noqa: ANN001
    """Run each ready-made program's smoke commands from the built bin folder; 1 on any
    failure. Output is not shown: help text only, and an exit code says enough."""
    if mac_app is not None:
        platform = "darwin"
        bin_dir = next(
            (mac_app / item for item in MAC_BIN_DIRS if (mac_app / item).is_dir()),
            mac_app / MAC_BIN_DIRS[0],
        )
    else:
        assert bundle is not None
        platform, bin_dir = "win32", bundle / "bin"
    failed = 0
    for program in natives:
        try:
            commands = program.smoke_commands(bin_dir, platform)
        except ReadyMadePinsError as error:
            print(error)
            failed = 1
            continue
        for command in commands:
            try:
                code = subprocess.run(
                    command, cwd=ROOT, capture_output=True, timeout=60, check=False
                ).returncode
            except (OSError, subprocess.TimeoutExpired) as error:
                code = None
                reason = type(error).__name__
                print(f"{program.name}: {Path(command[0]).name} could not be started ({reason})")
            if code is not None:
                print(f"{program.name}: {Path(command[0]).name} exit {code}")
            failed |= code != 0
    return failed


if __name__ == "__main__":
    raise SystemExit(main())

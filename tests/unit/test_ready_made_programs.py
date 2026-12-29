"""Ready-made programs of add-ons: pinned files placed under bin/<folder>
(tools/helper_programs.py).

Public Dusty lists none; these tests use a synthetic program in a temporary tree.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import fields, replace
from pathlib import Path

import pytest

from tools import (
    build_bundle,
    build_macos_app,
    check_bundle,
    check_helper_programs,
    check_macos_bundle,
    inventory_bundle,
    macos_notices,
)
from tools.helper_programs import ReadyMadeNotice, ReadyMadePinsError, load_ready_made_programs


def _write_tree(
    root: Path, natives: list[dict] | None, files: dict[str, bytes], win32: bool = False
) -> None:
    (root / "packaging/addons/sample").mkdir(parents=True)
    programs: dict = {"schema_version": 1, "programs": []}
    if natives is not None:
        programs["ready_made"] = natives
    (root / "packaging/addons/programs.json").write_text(json.dumps(programs))
    pins = {
        "folder": "sample",
        "platforms": {
            "darwin": {
                "source_commit": "0123456789abcdef0123",
                "files": {
                    name: {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                    for name, data in files.items()
                },
            }
        },
    }
    if win32:
        pins["platforms"]["win32"] = {
            "source_commit": "fedcba9876543210fedc",
            "files": pins["platforms"]["darwin"]["files"],
        }
    (root / "packaging/addons/sample/pins.json").write_text(json.dumps(pins))


SAMPLE = {
    "name": "sample",
    "folder": "sample",
    "pins": "packaging/addons/sample/pins.json",
    "licenses": "packaging/addons/sample/licenses",
    "smoke": [["sample-tool", "--help"]],
    # The notice built from ReadyMadeNotice's own fields, in their order.
    "notices": [
        dict(
            zip(
                [item.name for item in fields(ReadyMadeNotice)],
                [
                    "sample-engine",
                    "Sample engine",
                    "MIT",
                    "Copyright (c) The sample authors",
                    "https://example.invalid/sample",
                    "sample",
                    "ready-made programs and libraries",
                ],
                strict=True,
            )
        )
    ],
}
FILES = {"sample-tool": b"program bytes", "libsample.1.dylib": b"library bytes"}


def test_public_dusty_has_no_ready_made_programs(tmp_path: Path) -> None:
    assert load_ready_made_programs(tmp_path) == ()


def test_a_program_list_without_natives_has_none(tmp_path: Path) -> None:
    _write_tree(tmp_path, None, FILES)
    assert load_ready_made_programs(tmp_path) == ()


def test_ready_made_program_files_come_from_its_pins(tmp_path: Path) -> None:
    _write_tree(tmp_path, [SAMPLE], FILES)
    (program,) = load_ready_made_programs(tmp_path)
    assert (program.name, program.folder) == ("sample", "sample")
    files = program.files("darwin", tmp_path)
    assert [item.name for item in files] == sorted(FILES)
    assert {item.name: item.size_bytes for item in files} == {k: len(v) for k, v in FILES.items()}
    with pytest.raises(ReadyMadePinsError, match="pinned for win32"):
        program.files("win32", tmp_path)


@pytest.mark.parametrize(
    "change",
    [
        {"folder": "metal"},
        {"folder": "ffmpeg"},
        {"folder": "a/b"},
        {"folder": ".hidden"},
        {"pins": "resources/pins.json"},
        {"smoke": []},
        {"smoke": [[]]},
        {"smoke": [["bin/sample-tool"]]},
        {"smoke": [["sample-tool", 3]]},
    ],
)
def test_invalid_ready_made_programs_are_refused(tmp_path: Path, change: dict) -> None:
    _write_tree(tmp_path, [{**SAMPLE, **change}], FILES)
    with pytest.raises(ValueError, match="Invalid ready-made programs"):
        load_ready_made_programs(tmp_path)


def test_two_ready_made_programs_cannot_share_a_name(tmp_path: Path) -> None:
    _write_tree(tmp_path, [SAMPLE, {**SAMPLE, "folder": "other"}], FILES)
    with pytest.raises(ValueError, match="Invalid ready-made programs"):
        load_ready_made_programs(tmp_path)


@pytest.fixture
def sample_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The synthetic program, loaded by the build tools from the temporary tree."""
    root = tmp_path / "repo"
    root.mkdir()
    _write_tree(root, [SAMPLE], FILES)
    # Its pins file by its full path, so the tools read it from the temporary tree.
    natives = tuple(
        replace(item, pins=str(root / item.pins), licenses=str(root / item.licenses))
        for item in load_ready_made_programs(root)
    )
    for module in (build_macos_app, check_macos_bundle, macos_notices):
        monkeypatch.setattr(module, "load_ready_made_programs", lambda: natives)
    source = tmp_path / "staged"
    source.mkdir()
    for name, data in FILES.items():
        (source / name).write_bytes(data)
    return root, source


def test_the_builder_stages_each_pinned_file(sample_tree: tuple[Path, Path]) -> None:
    _root, source = sample_tree
    natives = build_macos_app.ready_made_natives({"sample": source})
    assert [program.destination for program in natives] == [
        "sample/libsample.1.dylib",
        "sample/sample-tool",
    ]
    for program in natives:
        build_macos_app.verify_source(program)


def test_the_builder_needs_every_source_and_size(sample_tree: tuple[Path, Path]) -> None:
    _root, source = sample_tree
    with pytest.raises(build_macos_app.BuildError, match="needs --program-files"):
        build_macos_app.ready_made_natives({})
    with pytest.raises(build_macos_app.BuildError, match="No ready-made program is named"):
        build_macos_app.ready_made_natives({"sample": source, "other": source})
    (source / "sample-tool").write_bytes(b"other bytes, other size")
    with pytest.raises(build_macos_app.BuildError, match="not its pinned size"):
        build_macos_app.ready_made_natives({"sample": source})


def _app(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, dict]:
    app = tmp_path / "Dusty.app"
    bin_dir = "Contents/Helpers/bin"
    for folder in ("cpu", "metal", "ffmpeg", "lifeline"):
        (app / bin_dir / folder).mkdir(parents=True)
    records = []
    for name, data in files.items():
        target = app / bin_dir / "sample" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        records.append(
            {"path": f"{bin_dir}/sample/{name}", "source_sha256": hashlib.sha256(data).hexdigest()}
        )
    return app, {"natives": records}


def test_the_bundle_check_accepts_the_pinned_files(
    sample_tree: tuple[Path, Path], tmp_path: Path
) -> None:
    app, manifest = _app(tmp_path, FILES)
    natives = check_macos_bundle.load_ready_made_programs()
    assert (
        check_macos_bundle.ready_made_program_findings(
            app, "Contents/Helpers/bin", manifest, natives
        )
        == []
    )


def test_the_bundle_check_refuses_extra_missing_and_unpinned_files(
    sample_tree: tuple[Path, Path], tmp_path: Path
) -> None:
    app, manifest = _app(tmp_path, {"sample-tool": FILES["sample-tool"], "extra": b"x"})
    (app / "Contents/Helpers/bin/stray").mkdir()
    manifest["natives"] = [r for r in manifest["natives"] if not r["path"].endswith("extra")]
    manifest["natives"][0]["source_sha256"] = "0" * 64
    natives = check_macos_bundle.load_ready_made_programs()
    findings = check_macos_bundle.ready_made_program_findings(
        app, "Contents/Helpers/bin", manifest, natives
    )
    assert "Unexpected bin folder: Contents/Helpers/bin/stray" in findings
    assert "Not a pinned file of sample: sample/extra" in findings
    assert (
        "Missing pinned file of sample: Contents/Helpers/bin/sample/libsample.1.dylib" in findings
    )
    assert "Not staged from its pinned source: Contents/Helpers/bin/sample/sample-tool" in findings


def test_public_bin_folders_pass_the_folder_check(tmp_path: Path) -> None:
    app, manifest = _app(tmp_path, {})
    assert (
        check_macos_bundle.ready_made_program_findings(
            app, "Contents/Helpers/bin", {"natives": []}, ()
        )
        == []
    )


def test_a_ready_made_program_file_carries_its_own_notice(sample_tree: tuple[Path, Path]) -> None:
    relative = "Contents/Helpers/bin/sample/sample-tool"
    assert macos_notices.attribute(relative, "Contents/Helpers/bin", {}) == ["sample-engine"]


@pytest.fixture
def windows_sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, tuple]:
    """The synthetic program with Windows pins, read from the temporary tree."""
    root = tmp_path / "win32-repo"
    root.mkdir()
    _write_tree(root, [SAMPLE], FILES, win32=True)
    natives = tuple(
        replace(item, pins=str(root / item.pins)) for item in load_ready_made_programs(root)
    )
    monkeypatch.setattr(build_bundle, "load_ready_made_programs", lambda: natives)
    built = tmp_path / "built"
    (built / "sample").mkdir(parents=True)
    for name, data in FILES.items():
        (built / "sample" / name).write_bytes(data)
    return built, natives


def test_windows_staging_places_the_pinned_files(
    windows_sample: tuple[Path, tuple], tmp_path: Path
) -> None:
    built, _natives = windows_sample
    bundle = tmp_path / "Dusty"
    build_bundle.stage_ready_made(bundle, built)
    assert sorted(path.name for path in (bundle / "bin/sample").iterdir()) == sorted(FILES)


def test_windows_staging_takes_the_folder_given_for_a_program(
    windows_sample: tuple[Path, tuple], tmp_path: Path
) -> None:
    built, _natives = windows_sample
    given = tmp_path / "given"
    (built / "sample").rename(given)
    bundle = tmp_path / "Dusty"
    build_bundle.stage_ready_made(bundle, tmp_path / "nowhere", sources={"sample": given})
    assert sorted(path.name for path in (bundle / "bin/sample").iterdir()) == sorted(FILES)


def test_windows_staging_refuses_a_folder_given_for_no_program(
    windows_sample: tuple[Path, tuple], tmp_path: Path
) -> None:
    built, _natives = windows_sample
    with pytest.raises(ValueError, match="No ready-made program is named other"):
        build_bundle.stage_ready_made(
            tmp_path / "Dusty", built, sources={"other": built / "sample"}
        )
    assert not (tmp_path / "Dusty").exists()


@pytest.mark.parametrize("given", [["sample"], ["=folder"], ["sample=a", "sample=b"]])
def test_the_windows_build_refuses_a_bad_program_files_option(given: list[str]) -> None:
    arguments = [item for value in given for item in ("--program-files", value)]
    with pytest.raises(SystemExit):
        build_bundle.main(arguments)


def test_the_windows_build_passes_the_given_folders_to_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged: list[tuple[Path, dict | None]] = []
    root = tmp_path / "repo"
    (root / "dist").mkdir(parents=True)
    monkeypatch.setattr(build_bundle, "ROOT", root)
    monkeypatch.setattr(build_bundle, "write_version", lambda path: None)
    monkeypatch.setattr(build_bundle, "make_icon", lambda: None)
    monkeypatch.setattr(build_bundle.subprocess, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        build_bundle, "stage", lambda bundle, sources=None: staged.append((bundle, sources))
    )
    monkeypatch.setattr(build_bundle, "find_redist", lambda: tmp_path)
    monkeypatch.setattr(build_bundle, "stage_crt", lambda *args: None)
    build_bundle.main(["--program-files", f"sample={tmp_path / 'given'}"])
    build_bundle.main([])
    assert staged == [
        (root / "dist/Dusty", {"sample": (tmp_path / "given").resolve()}),
        (root / "dist/Dusty", {}),
    ]


def test_windows_staging_refuses_a_changed_file(
    windows_sample: tuple[Path, tuple], tmp_path: Path
) -> None:
    built, _natives = windows_sample
    (built / "sample/sample-tool").write_bytes(b"other bytes, other size")
    with pytest.raises(ValueError, match="not its pinned size"):
        build_bundle.stage_ready_made(tmp_path / "Dusty", built)
    (built / "sample/sample-tool").write_bytes(b"program byteZ")
    with pytest.raises(ValueError, match="differs from its pin"):
        build_bundle.stage_ready_made(tmp_path / "Dusty", built)


def test_windows_staging_stops_without_windows_pins(
    sample_tree: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    natives = check_macos_bundle.load_ready_made_programs()
    monkeypatch.setattr(build_bundle, "load_ready_made_programs", lambda: natives)
    with pytest.raises(ValueError, match="pinned for win32"):
        build_bundle.stage_ready_made(tmp_path / "Dusty", tmp_path)


def test_public_windows_staging_places_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_bundle, "load_ready_made_programs", lambda: ())
    build_bundle.stage_ready_made(tmp_path / "Dusty", tmp_path)
    assert not (tmp_path / "Dusty").exists()


def _windows_bundle(tmp_path: Path, files: dict[str, bytes]) -> Path:
    bundle = tmp_path / "Dusty"
    for folder in ("cpu", "vulkan", "ffmpeg"):
        (bundle / "bin" / folder).mkdir(parents=True)
    for name, data in files.items():
        (bundle / "bin/sample").mkdir(parents=True, exist_ok=True)
        (bundle / "bin/sample" / name).write_bytes(data)
    return bundle


def test_the_windows_check_accepts_the_pinned_files(
    windows_sample: tuple[Path, tuple], tmp_path: Path
) -> None:
    _built, natives = windows_sample
    assert check_bundle.ready_made_findings(_windows_bundle(tmp_path, FILES), natives) == []


def test_the_windows_check_refuses_extra_missing_changed_and_unpinned(
    windows_sample: tuple[Path, tuple], sample_tree: tuple[Path, Path], tmp_path: Path
) -> None:
    _built, natives = windows_sample
    bundle = _windows_bundle(tmp_path, {"sample-tool": b"program byteZ", "extra": b"x"})
    (bundle / "bin/stray").mkdir()
    findings = check_bundle.ready_made_findings(bundle, natives)
    assert "Unexpected bin folder: bin/stray" in findings
    assert "Not a pinned file of sample: bin/sample/extra" in findings
    assert "Missing pinned file of sample: bin/sample/libsample.1.dylib" in findings
    assert "Differs from its pin: bin/sample/sample-tool" in findings
    darwin_only = check_macos_bundle.load_ready_made_programs()
    assert any(
        "pinned for win32" in item for item in check_bundle.ready_made_findings(bundle, darwin_only)
    )


def test_public_windows_bin_folders_pass_the_check(tmp_path: Path) -> None:
    assert check_bundle.ready_made_findings(_windows_bundle(tmp_path, {}), ()) == []


def test_the_windows_inventory_credits_a_program_file_to_its_notice(
    windows_sample: tuple[Path, tuple],
) -> None:
    _built, natives = windows_sample
    assert inventory_bundle.ready_made_keys("bin/sample/sample-tool", natives) == {"sample-engine"}
    assert inventory_bundle.ready_made_keys("bin/cpu/engine.exe", natives) == set()
    (item,) = inventory_bundle.ready_made_components(natives).values()
    assert (item["name"], item["version"], item["license"]) == (
        "sample-engine",
        "source fedcba987654",
        "MIT",
    )


def test_smoke_commands_name_pinned_programs_in_the_bin_folder(tmp_path: Path) -> None:
    _write_tree(tmp_path, [SAMPLE], FILES)
    (program,) = load_ready_made_programs(tmp_path)
    program = replace(program, pins=str(tmp_path / program.pins))
    assert program.smoke_commands(tmp_path / "bin", "darwin") == (
        [str(tmp_path / "bin/sample/sample-tool"), "--help"],
    )
    with pytest.raises(ReadyMadePinsError, match="pinned for win32"):
        program.smoke_commands(tmp_path / "bin", "win32")
    other = replace(program, smoke=(("not-pinned",),))
    with pytest.raises(ReadyMadePinsError, match="not-pinned is not pinned for darwin"):
        other.smoke_commands(tmp_path / "bin", "darwin")


def _smoke_app(tmp_path: Path, exit_code: int) -> tuple[Path, tuple]:
    _write_tree(tmp_path, [SAMPLE], FILES)
    natives = tuple(
        replace(item, pins=str(tmp_path / item.pins)) for item in load_ready_made_programs(tmp_path)
    )
    folder = tmp_path / "Dusty.app/Contents/Helpers/bin/sample"
    folder.mkdir(parents=True)
    tool = folder / "sample-tool"
    tool.write_text(f"#!/bin/sh\nexit {exit_code}\n")
    tool.chmod(0o755)
    return tmp_path / "Dusty.app", natives


@pytest.mark.skipif(sys.platform == "win32", reason="the fake program is a shell script")
def test_the_helper_check_runs_each_smoke_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app, natives = _smoke_app(tmp_path, 0)
    assert check_helper_programs.smoke_ready_made(app, None, natives) == 0
    assert capsys.readouterr().out == "sample: sample-tool exit 0\n"


@pytest.mark.skipif(sys.platform == "win32", reason="the fake program is a shell script")
def test_the_helper_check_fails_a_smoke_command_that_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app, natives = _smoke_app(tmp_path, 3)
    assert check_helper_programs.smoke_ready_made(app, None, natives) == 1
    assert capsys.readouterr().out == "sample: sample-tool exit 3\n"


def test_the_helper_check_fails_a_missing_smoke_program(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app, natives = _smoke_app(tmp_path, 0)
    (app / "Contents/Helpers/bin/sample/sample-tool").unlink()
    assert check_helper_programs.smoke_ready_made(app, None, natives) == 1
    assert "could not be started" in capsys.readouterr().out


def test_the_helper_check_refuses_smoke_without_windows_pins(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _app, natives = _smoke_app(tmp_path, 0)
    assert check_helper_programs.smoke_ready_made(None, tmp_path / "Dusty", natives) == 1
    assert "pinned for win32" in capsys.readouterr().out

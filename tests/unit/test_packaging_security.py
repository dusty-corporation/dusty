"""Exact platform and redistribution contracts, including negative evidence."""

import hashlib
import json
import shutil
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "win32":
    pytest.skip(
        "Windows-only: PE import pins and Microsoft runtime staging (pefile is win32-only)",
        allow_module_level=True,
    )

from tools import (  # noqa: E402
    check_licenses,
    check_pe_imports,
    helper_programs,
    stage_microsoft_runtime,
)

ROOT = Path(__file__).resolve().parents[2]


def one_program_allowing(name: str, sha: str) -> tuple[SimpleNamespace, ...]:
    """A program named dusty-x whose folder may hold _internal/<name> with this SHA-256."""
    return (SimpleNamespace(name="dusty-x", vendor_pes=((f"_internal/{name}", sha),)),)


def test_a_program_folder_needs_no_pinned_platform_pe_but_checks_those_it_holds(
    tmp_path: Path, monkeypatch
) -> None:
    content = b"MZ-platform-test"
    functions = ["WSAGetLastError", "getsockopt", "send"]
    pins = {
        "python312.dll": {"sha256": hashlib.sha256(content).hexdigest(), "ws2_32": functions},
        "qt6core.dll": {"sha256": "0" * 64, "ws2_32": functions},
    }
    (tmp_path / "python312.dll").write_bytes(content)
    monkeypatch.setattr(check_pe_imports, "imports", lambda _: {"ws2_32.dll": list(functions)})
    assert check_pe_imports.check(tmp_path, pins, require_all=False)[0] == []
    assert check_pe_imports.check(tmp_path, pins)[0] == ["Required pinned platform PE is missing"]
    (tmp_path / "python312.dll").write_bytes(content + b"changed")
    assert check_pe_imports.check(tmp_path, pins, require_all=False)[0] == [
        "Platform PE hash or Winsock function set changed: python312.dll"
    ]


def test_a_program_may_carry_a_microsoft_named_pe_only_with_its_exact_hash(
    tmp_path: Path, monkeypatch
) -> None:
    bundle = tmp_path / "bundle"
    built = bundle / "dusty-x/_internal/built.dll"
    built.parent.mkdir(parents=True)
    built.write_bytes(b"MZ-built-from-source")
    monkeypatch.setattr(stage_microsoft_runtime, "microsoft_vendor", lambda p: p.suffix == ".dll")
    monkeypatch.setattr(stage_microsoft_runtime, "imports", lambda p: {})
    monkeypatch.setattr(
        stage_microsoft_runtime, "runtime_pins", lambda: {"folder": "x", "files": {}}
    )
    sha = stage_microsoft_runtime.sha256(built)
    monkeypatch.setattr(
        helper_programs, "load_programs", lambda: one_program_allowing("built.dll", sha)
    )
    stage_microsoft_runtime.stage(bundle, tmp_path / "redist", tmp_path / "receipt.json")
    monkeypatch.setattr(
        helper_programs, "load_programs", lambda: one_program_allowing("built.dll", "0" * 64)
    )
    with pytest.raises(ValueError, match="Unapproved Microsoft PE"):
        stage_microsoft_runtime.stage(bundle, tmp_path / "redist", tmp_path / "receipt.json")


@pytest.mark.parametrize("mutation", ["none", "hash", "functions", "dns", "other-pe", "missing"])
def test_platform_pin_contract(tmp_path: Path, monkeypatch, mutation: str) -> None:
    content = b"MZ-platform-test"
    target = tmp_path / "python312.dll"
    target.write_bytes(content)
    functions = ["WSAGetLastError", "getsockopt", "send"]
    libraries = {"ws2_32.dll": functions}
    pins = {
        "python312.dll": {"sha256": hashlib.sha256(content).hexdigest(), "ws2_32": functions.copy()}
    }
    if mutation == "hash":
        target.write_bytes(content + b"changed")
    elif mutation == "functions":
        libraries["ws2_32.dll"] = functions + ["connect"]
    elif mutation == "dns":
        libraries["dnsapi.dll"] = ["DnsQuery_W"]
    elif mutation == "other-pe":
        (tmp_path / "renamed.data").write_bytes(content)
    elif mutation == "missing":
        target.unlink()
    monkeypatch.setattr(check_pe_imports, "imports", lambda _: libraries)
    findings, checked = check_pe_imports.check(tmp_path, pins)
    assert bool(findings) == (mutation != "none")
    if mutation == "other-pe":
        assert len(checked) == 2  # PE signature, not an extension allowlist.


@pytest.fixture
def crt_evidence(tmp_path: Path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    redist = tmp_path / "VisualStudio/VC/redist"
    source = redist / "MSVC/14.44.35112/x64/Microsoft.VC143.CRT/vcruntime140.dll"
    source.parent.mkdir(parents=True)
    shutil.copyfile(Path(sys.base_prefix) / "vcruntime140.dll", source)
    target = bundle / "vcruntime140.dll"
    shutil.copyfile(source, target)
    shutil.copytree(ROOT / "packaging/licenses/microsoft", bundle / "licenses/microsoft")
    eula = (bundle / "licenses/microsoft/runtime-eula.txt").read_text(encoding="utf-8")
    (bundle / "THIRD_PARTY_NOTICES.md").write_text(eula, encoding="utf-8")
    record = {
        "path": target.name,
        "source": str(source),
        "redist": str(redist),
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "version": stage_microsoft_runtime.file_version(target),
        "imported_by": ["app.exe"],
        "basis": "VS2022-Community-section-4/Visual-C++-Runtime-Files",
    }
    pinned = {
        "files": {"vcruntime140.dll": {"sha256": record["sha256"], "version": record["version"]}}
    }
    monkeypatch.setattr(check_licenses, "runtime_pins", lambda: pinned)
    monkeypatch.setattr(
        check_licenses,
        "crt_importers",
        lambda _: {"vcruntime140.dll/vcruntime140.dll": ["app.exe"]},
    )
    return bundle, {"microsoft_runtime": [record]}


def test_a_renamed_crt_copy_is_checked_against_the_pinned_file(crt_evidence, monkeypatch) -> None:
    """A wheel imports its CRT copy by a renamed name; staging fills it with the pinned file."""
    bundle, inventory = crt_evidence
    record = inventory["microsoft_runtime"][0]
    renamed = "vcruntime140-0123456789abcdef0123456789abcdef.dll"
    (bundle / "vcruntime140.dll").rename(bundle / renamed)
    record["path"] = renamed
    monkeypatch.setattr(
        check_licenses, "crt_importers", lambda _: {f"{renamed}/{renamed}": ["app.exe"]}
    )
    actual = {
        path.relative_to(bundle).as_posix(): path for path in bundle.rglob("*") if path.is_file()
    }
    assert check_licenses.check_microsoft(bundle, inventory, actual) == []
    (bundle / renamed).write_bytes((bundle / renamed).read_bytes() + b"changed")
    assert check_licenses.check_microsoft(bundle, inventory, actual)


@pytest.mark.parametrize(
    "mutation",
    [
        "none",
        "bytes",
        "receipt",
        "debug",
        "pdf",
        "terms",
        "other-ms",
        "unused",
        "owner-pin",
        "allowed-ms",
        "allowed-ms-other-bytes",
    ],
)
def test_microsoft_exception_requires_evidence(crt_evidence, monkeypatch, mutation: str) -> None:
    bundle, inventory = crt_evidence
    record = inventory["microsoft_runtime"][0]
    if mutation.startswith("allowed-ms"):
        # A Microsoft-named PE that a program's own entry allows by its exact hash.
        built = bundle / "dusty-x/_internal/built.dll"
        built.parent.mkdir(parents=True)
        shutil.copyfile(bundle / "vcruntime140.dll", built)
        sha = hashlib.sha256(built.read_bytes()).hexdigest()
        if mutation == "allowed-ms-other-bytes":
            sha = "0" * 64
        monkeypatch.setattr(
            check_licenses, "load_programs", lambda: one_program_allowing("built.dll", sha)
        )
    if mutation == "bytes":
        record["sha256"] = "0" * 64
    elif mutation == "receipt":
        inventory["microsoft_runtime"] = []
    elif mutation == "debug":
        original = Path(record["source"])
        debug = original.parent / "debug_nonredist" / original.name
        debug.parent.mkdir()
        shutil.copyfile(original, debug)
        record["source"] = str(debug)
    elif mutation == "pdf":
        (bundle / "licenses/microsoft/community-2022.pdf").write_bytes(b"changed")
    elif mutation == "terms":
        (bundle / "THIRD_PARTY_NOTICES.md").write_text("terms omitted", encoding="utf-8")
    elif mutation == "unused":
        record["imported_by"] = []
    elif mutation == "owner-pin":
        record["version"] = "0.0.0.0"
    elif mutation == "other-ms":
        shutil.copyfile(bundle / "vcruntime140.dll", bundle / "unapproved-microsoft.dll")
    actual = {
        path.relative_to(bundle).as_posix(): path for path in bundle.rglob("*") if path.is_file()
    }
    findings = check_licenses.check_microsoft(bundle, inventory, actual)
    assert bool(findings) == (mutation not in {"none", "allowed-ms"})
    assert not check_licenses.allowed_license("unrelated", check_licenses.MSVC_LICENSE)


def test_runtime_license_and_test_only_docx() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["license"] == "Apache-2.0"
    assert check_licenses.allowed_license("dusty", project["project"]["license"])
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert {"python-docx", "lxml"}.isdisjoint(check_licenses.runtime_packages(lock))
    pins = json.loads(check_pe_imports.PINS.read_text(encoding="utf-8"))
    assert set(pins) == {"python312.dll", "qt6core.dll"}


def test_crt_staging_prunes_unused_and_records_replacement(tmp_path: Path, monkeypatch) -> None:
    redist = tmp_path / "VS/VC/redist"
    source = redist / "MSVC/14.44.35112/x64/Microsoft.VC143.CRT/vcruntime140.dll"
    source.parent.mkdir(parents=True)
    shutil.copyfile(Path(sys.base_prefix) / "vcruntime140.dll", source)
    bundle = tmp_path / "bundle"
    folder = bundle / "dusty"
    folder.mkdir(parents=True)
    target = folder / source.name
    shutil.copyfile(source, target)
    shutil.copyfile(source, folder / "vcruntime140_threads.dll")
    (folder / "app.exe").write_bytes(b"MZ-test")
    monkeypatch.setattr(stage_microsoft_runtime, "microsoft_vendor", lambda p: p.suffix == ".dll")
    monkeypatch.setattr(
        stage_microsoft_runtime,
        "imports",
        lambda p: ({"vcruntime140.dll": []} if p.name == "app.exe" else {}),
    )
    pin_sha = stage_microsoft_runtime.sha256(source)
    monkeypatch.setattr(
        stage_microsoft_runtime,
        "runtime_pins",
        lambda: {
            "folder": "MSVC/14.44.35112/x64/Microsoft.VC143.CRT",
            "files": {
                source.name: {
                    "sha256": pin_sha,
                    "version": stage_microsoft_runtime.file_version(source),
                }
            },
        },
    )
    receipt = tmp_path / "receipt.json"
    stage_microsoft_runtime.stage(bundle, redist, receipt)
    assert not (folder / "vcruntime140_threads.dll").exists()
    record = json.loads(receipt.read_text())["files"][0]
    assert record["imported_by"] == ["dusty/app.exe"]
    assert record["collected_sha256"] == record["sha256"]
    source.write_bytes(source.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="the maintainer's pinned copy"):
        stage_microsoft_runtime.stage(bundle, redist, receipt)


def test_helper_runtime_files_come_from_the_pinned_copies(tmp_path: Path, monkeypatch) -> None:
    """A wheel's renamed msvcp140 and a CRT PyInstaller left out are staged."""
    redist = tmp_path / "VS/VC/redist"
    folder = redist / "MSVC/14.44.35112/x64/Microsoft.VC143.CRT"
    folder.mkdir(parents=True)
    shutil.copyfile(Path(sys.base_prefix) / "vcruntime140.dll", folder / "msvcp140.dll")
    shutil.copyfile(Path(sys.base_prefix) / "vcruntime140.dll", folder / "msvcp140_1.dll")
    bundle = tmp_path / "bundle"
    internal = bundle / "dusty-helper/_internal"
    (internal / "vendored.libs").mkdir(parents=True)
    renamed = internal / "vendored.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"
    # A real PE that differs from the pinned file: staging reads the version of
    # every collected copy before it replaces it.
    shutil.copyfile(Path(sys.base_prefix) / "vcruntime140_1.dll", renamed)
    (internal / "helper.pyd").write_bytes(b"MZ-test")
    monkeypatch.setattr(stage_microsoft_runtime, "microsoft_vendor", lambda p: p.suffix == ".dll")
    monkeypatch.setattr(
        stage_microsoft_runtime,
        "imports",
        lambda p: ({renamed.name: [], "msvcp140_1.dll": []} if p.name == "helper.pyd" else {}),
    )
    files = {
        name: {
            "sha256": stage_microsoft_runtime.sha256(folder / name),
            "version": stage_microsoft_runtime.file_version(folder / name),
        }
        for name in ("msvcp140.dll", "msvcp140_1.dll")
    }
    monkeypatch.setattr(
        stage_microsoft_runtime,
        "runtime_pins",
        lambda: {"folder": "MSVC/14.44.35112/x64/Microsoft.VC143.CRT", "files": files},
    )
    receipt = tmp_path / "receipt.json"
    stage_microsoft_runtime.stage(bundle, redist, receipt)
    assert renamed.read_bytes() == (folder / "msvcp140.dll").read_bytes()
    assert (internal / "msvcp140_1.dll").read_bytes() == (folder / "msvcp140_1.dll").read_bytes()
    records = {Path(item["path"]).name for item in json.loads(receipt.read_text())["files"]}
    assert records == {renamed.name, "msvcp140_1.dll"}

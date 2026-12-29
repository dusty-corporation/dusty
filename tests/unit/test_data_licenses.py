"""A license approved for data only, by the Owner on 2026-11-20 (ADR 0040): a made-up data
component, x-weights, in both license gates. ALLOWED itself is unchanged."""

import hashlib
import json

import pytest
from test_macos_notices import generated, mac_libpython

from tools import check_licenses
from tools import macos_notices as notices

DATA_LICENSE = "CC-BY-4.0"
TEXT = "licenses/data/x-weights/LICENSE.txt"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_data_license_is_not_on_the_general_list() -> None:
    assert DATA_LICENSE not in check_licenses.ALLOWED
    assert not check_licenses.allowed_license("x-weights", DATA_LICENSE)
    assert check_licenses.DATA_ONLY == {DATA_LICENSE}


@pytest.fixture
def windows_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(check_licenses, "load_programs", lambda: ())
    monkeypatch.setattr(check_licenses, "check_microsoft", lambda *_: [])
    files = {
        "resources/x-weights.bin": (b"weights", ["x-weights"]),
        TEXT: (b"the license, in full", ["dusty"]),
        "dusty/dusty.exe": (b"program", ["dusty"]),
    }
    rows = []
    for name, (data, components) in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rows.append({"path": name, "sha256": sha(data), "components": components})
    inventory = {
        "components": {
            "dusty": {"name": "dusty", "license": "Apache-2.0"},
            "x-weights": {
                "name": "x-weights",
                "license": DATA_LICENSE,
                "kind": "data",
                "texts": [TEXT.removeprefix("licenses/")],
            },
        },
        "files": rows,
    }
    return tmp_path, inventory


def windows_findings(root, inventory) -> list[str]:
    path = root.parent / "inventory.json"
    path.write_text(json.dumps(inventory), encoding="utf-8")
    return check_licenses.check_bundle(root, path)


REFUSED = f"x-weights: unapproved or unknown bundled license: {DATA_LICENSE}"


def test_windows_approves_it_for_data_with_its_text(windows_bundle) -> None:
    assert windows_findings(*windows_bundle) == []


@pytest.mark.parametrize("change", ["code", "no-kind", "no-texts", "text-missing"])
def test_windows_refuses_it_for_code_or_without_its_text(windows_bundle, change) -> None:
    root, inventory = windows_bundle
    entry = inventory["components"]["x-weights"]
    if change == "code":
        entry["kind"], entry["linkage"] = "code", "shared"
    elif change == "no-kind":
        del entry["kind"]
    elif change == "no-texts":
        entry["texts"] = []
    else:
        entry["texts"] = ["data/x-weights/MISSING.txt"]
    assert REFUSED in windows_findings(root, inventory)


def mac_with_data(tmp_path, *, linkage="data", texts=True):
    app, _, inventory = generated(tmp_path)
    inventory["open_items"] = []
    text = app / "Contents/Resources" / TEXT
    text.parent.mkdir(parents=True, exist_ok=True)
    text.write_bytes(b"the license, in full")
    inventory["files"] = sorted({*inventory["files"], text.relative_to(app).as_posix()})
    inventory["components"]["x-weights"] = {
        "license": DATA_LICENSE,
        "linkage": linkage,
        "texts": [TEXT.removeprefix("licenses/")] if texts else [],
    }
    path = tmp_path / "audit" / notices.INVENTORY
    path.write_text(json.dumps(inventory), encoding="utf-8")
    return app, path


@mac_libpython
def test_mac_approves_it_for_data_with_its_text(tmp_path) -> None:
    app, path = mac_with_data(tmp_path)
    assert check_licenses.check_macos_bundle(app, path) == []


@mac_libpython
@pytest.mark.parametrize("change", ["code", "no-texts", "text-missing", "text-removed"])
def test_mac_refuses_it_for_code_or_without_its_text(tmp_path, change) -> None:
    app, path = mac_with_data(
        tmp_path, linkage="shared" if change == "code" else "data", texts=change != "no-texts"
    )
    if change == "text-removed":
        # Staged and listed, then taken out of the app before the check.
        (app / "Contents/Resources" / TEXT).unlink()
    if change == "text-missing":
        inventory = json.loads(path.read_text(encoding="utf-8"))
        inventory["components"]["x-weights"]["texts"] = ["data/x-weights/MISSING.txt"]
        path.write_text(json.dumps(inventory), encoding="utf-8")
    assert REFUSED in check_licenses.check_macos_bundle(app, path)

"""A runtime library exception only for the exact files a program names."""

import dataclasses
import hashlib
import json
from types import SimpleNamespace

import pytest

from tools import check_licenses
from tools import static_runtimes as policy
from tools.helper_programs import StaticRuntime
from tools.inventory_bundle import static_runtime_components

LICENSE = "GPL-3.0-or-later WITH GCC-exception-3.1"
LIBRARY = b"a library built with gcc"
TEXT = b"the runtime library exception, in full"
LINKED = "dusty-x/_internal/libs/libmath.dll"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def naming(**changes) -> tuple[SimpleNamespace, ...]:
    """A program named dusty-x whose libmath.dll links a runtime under LICENSE."""
    runtime = StaticRuntime(
        key="x-runtime",
        license=LICENSE,
        version="1",
        source="https://example.invalid/runtime",
        copyright="Copyright the runtime's authors",
        files=(("_internal/libs/libmath.dll", sha(LIBRARY)),),
        text="x/LICENSE.txt",
        text_sha256=sha(TEXT),
    )
    return (
        SimpleNamespace(name="dusty-x", static_runtimes=(dataclasses.replace(runtime, **changes),)),
    )


@pytest.fixture
def bundle(tmp_path):
    files = {
        LINKED: (LIBRARY, ["x-library", "x-runtime"]),
        "licenses/x/LICENSE.txt": (TEXT, ["dusty"]),
        "dusty-x/dusty-x.exe": (b"program", ["dusty"]),
    }
    rows = []
    for name, (data, components) in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rows.append({"path": name, "sha256": sha(data), "components": components})
    runtime = {"name": "x-runtime", "license": LICENSE, "version": "1", "linkage": "static"}
    inventory = {
        "components": {
            "dusty": {"name": "dusty", "license": "Apache-2.0"},
            "x-library": {"name": "x-library", "license": "BSD-3-Clause"},
            "x-runtime": runtime,
        },
        "files": rows,
    }
    return tmp_path, inventory


def test_the_exception_is_exact_and_never_a_general_grant(bundle) -> None:
    root, inventory = bundle
    assert policy.approved(root, inventory, "x-runtime", naming())
    assert policy.missing(root, inventory, naming()) == []
    assert not check_licenses.allowed_license("x-runtime", LICENSE)
    assert not check_licenses.allowed_license("anything", LICENSE)


@pytest.mark.parametrize("name", [LINKED, "licenses/x/LICENSE.txt"])
def test_changed_bytes_fail_even_with_a_forged_inventory_hash(bundle, name) -> None:
    root, inventory = bundle
    path = root / name
    path.write_bytes(path.read_bytes() + b"changed")
    for item in inventory["files"]:
        if item["path"] == name:
            item["sha256"] = sha(path.read_bytes())
    assert not policy.approved(root, inventory, "x-runtime", naming())


@pytest.mark.parametrize(
    "change",
    [
        "extra-file",
        "unattributed",
        "license",
        "declared-license",
        "version",
        "linkage",
        "name",
        "text-missing",
        "other-key",
    ],
)
def test_scope_changes_fail(bundle, change) -> None:
    root, inventory = bundle
    programs = naming()
    key = "x-runtime"
    component = inventory["components"]["x-runtime"]
    if change == "extra-file":
        inventory["files"][2]["components"].append("x-runtime")
    elif change == "unattributed":
        inventory["files"][0]["components"].remove("x-runtime")
    elif change == "license":
        component["license"] = "GPL-3.0-or-later"
    elif change == "declared-license":
        # A program may not widen the exception to a license of its choosing.
        programs = naming(license="GPL-3.0-or-later")
        component["license"] = "GPL-3.0-or-later"
    elif change == "text-missing":
        (root / "licenses/x/LICENSE.txt").unlink()
    elif change == "other-key":
        key = "x-library"
    else:
        component[change] = "unapproved"
    assert not policy.approved(root, inventory, key, programs)


def test_a_named_runtime_must_be_in_the_inventory(bundle) -> None:
    root, inventory = bundle
    del inventory["components"]["x-runtime"]
    assert policy.missing(root, inventory, naming()) == [
        "x-runtime: a static runtime its program names is not in the inventory"
    ]
    assert policy.missing(root / "another bundle", inventory, naming()) == []


def test_the_license_gate_allows_it_only_where_it_is_named(bundle, monkeypatch) -> None:
    root, inventory = bundle
    monkeypatch.setattr(check_licenses, "load_programs", naming)
    monkeypatch.setattr(check_licenses, "check_microsoft", lambda *_: [])
    path = root.parent / "inventory.json"
    path.write_text(json.dumps(inventory), encoding="utf-8")
    assert check_licenses.check_bundle(root, path) == []
    # The same license on a component no program names fails.
    inventory["components"]["x-library"]["license"] = LICENSE
    path.write_text(json.dumps(inventory), encoding="utf-8")
    assert check_licenses.check_bundle(root, path) == [
        f"x-library: unapproved or unknown bundled license: {LICENSE}"
    ]
    monkeypatch.setattr(check_licenses, "load_programs", lambda: ())
    findings = check_licenses.check_bundle(root, path)
    assert f"x-runtime: unapproved or unknown bundled license: {LICENSE}" in findings


def test_the_inventory_names_the_runtime_only_for_its_files() -> None:
    (component,) = static_runtime_components(LINKED, naming()).values()
    assert component == {
        "name": "x-runtime",
        "version": "1",
        "license": LICENSE,
        "source": "https://example.invalid/runtime",
        "linkage": "static",
    }
    assert static_runtime_components("dusty-x/_internal/libs/other.dll", naming()) == {}
    assert static_runtime_components("dusty/_internal/libs/libmath.dll", naming()) == {}

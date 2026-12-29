"""Check live job guards, not a separate unused model of workflow behavior."""

import shutil

import pytest

from tools.check_workflow_budget import (
    LIGHT_CAP_MINUTES,
    LIGHT_TESTS,
    ROOT,
    check,
    check_light,
    condition,
    enabled,
    jobs,
)

HEAVY_JOBS = {"checks", "offline", "installer-upload-regression", "macos", "packaging-spike"}

# A made-up light check in the approved shape. The real light.yml is private and
# is not exported, so these tests do not depend on it.
LIGHT_TEXT = """\
# A comment line is allowed.
name: Light check

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read

jobs:
  light:
    if: github.event.repository.private == true && github.event_name == 'pull_request'
    runs-on: windows-latest
    timeout-minutes: 10
    concurrency:
      group: light-${{ github.event.pull_request.number }}
      cancel-in-progress: true
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
      - name: Unit tests
        run: python -m TESTS -rs --durations=25
""".replace("TESTS", LIGHT_TESTS)


def workflows(tmp_path, light=None):
    shutil.copytree(ROOT / ".github/workflows", tmp_path / ".github/workflows")
    (tmp_path / ".github/workflows/light.yml").unlink(missing_ok=True)
    if light is not None:
        (tmp_path / ".github/workflows/light.yml").write_text(light, encoding="utf-8")
    return tmp_path


def test_all_live_workflows_have_visibility_guards():
    assert check() == []


def test_the_approved_light_check_passes_and_so_does_a_tree_without_one(tmp_path):
    assert check_light(LIGHT_TEXT) == []
    assert check(workflows(tmp_path / "with", LIGHT_TEXT)) == []
    assert check(workflows(tmp_path / "without")) == []


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("event", ["push", "pull_request", "workflow_dispatch"])
def test_ci_visibility_truth_table(private, event):
    actual = jobs((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    running = {name for name, body in actual.items() if enabled(condition(body), private, event)}
    assert running == (set() if private and event != "workflow_dispatch" else HEAVY_JOBS)


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("event", ["push", "pull_request", "workflow_dispatch"])
def test_the_light_job_runs_only_on_private_pull_requests(private, event):
    actual = jobs(LIGHT_TEXT)
    running = {name for name, body in actual.items() if enabled(condition(body), private, event)}
    assert running == ({"light"} if private and event == "pull_request" else set())


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_private_release_has_no_runnable_job_even_for_a_tag(event):
    actual = jobs((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    assert not any(enabled(condition(body), True, event) for body in actual.values())
    assert all(enabled(condition(body), False, event) for body in actual.values())


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_every_automatic_private_workflow_runs_at_most_the_light_job(event):
    for file in (ROOT / ".github/workflows").glob("*.yml"):
        actual = jobs(file.read_text(encoding="utf-8"))
        running = {name for name, body in actual.items() if enabled(condition(body), True, event)}
        light = file.name == "light.yml" and event == "pull_request"
        assert running == ({"light"} if light else set()), file.name


def test_full_private_dispatch_is_available_except_release_creation_and_the_light_check():
    for file in (ROOT / ".github/workflows").glob("*.yml"):
        actual = jobs(file.read_text(encoding="utf-8"))
        running = {
            name
            for name, body in actual.items()
            if enabled(condition(body), True, "workflow_dispatch")
        }
        expected = set() if file.name in {"release.yml", "light.yml"} else set(actual)
        assert running == expected, file.name


@pytest.mark.parametrize("damage", ["missing", "release", "name", "cheap-ci-job", "extra-file"])
def test_visibility_policy_rejects_budget_bypasses(tmp_path, damage):
    root = workflows(tmp_path)
    file = root / ".github/workflows/ci.yml"
    text = file.read_text(encoding="utf-8")
    if damage == "missing":
        text = text.replace("    if:", "    removed:", 1)
    elif damage == "name":
        text = text.replace(
            "github.event.repository.private == false", "github.repository == 'x/y'"
        )
    elif damage == "cheap-ci-job":
        text = text.replace("jobs:\n", "jobs:\n  source:\n" + LIGHT_TEXT.split("  light:\n")[1], 1)
    elif damage == "extra-file":
        file = root / ".github/workflows/extra.yml"
        text = LIGHT_TEXT.replace("  light:", "  extra:")
    else:
        file = root / ".github/workflows/release.yml"
        text = file.read_text(encoding="utf-8").replace("    if:", "    removed:", 1)
    file.write_text(text, encoding="utf-8")
    assert check(root)


LIGHT_DAMAGE = {
    "push": ("on:\n", "on:\n  push:\n"),
    "dispatch": ("on:\n", "on:\n  workflow_dispatch:\n"),
    "target": ("  pull_request:\n", "  pull_request_target:\n"),
    "no-types": ("    types: [opened, synchronize, reopened]\n", ""),
    "write": ("  contents: read\n", "  contents: write\n"),
    "job-permissions": ("    runs-on:", "    permissions:\n      contents: write\n    runs-on:"),
    "secret": ("    steps:\n", "    env:\n      T: ${{ secrets.T }}\n    steps:\n"),
    "push-guard": ("github.event_name == 'pull_request'", "github.event_name == 'push'"),
    "linux": ("windows-latest", "ubuntu-latest"),
    "no-cap": ("    timeout-minutes: 10\n", ""),
    "over-cap": ("timeout-minutes: 10", f"timeout-minutes: {LIGHT_CAP_MINUTES + 1}"),
    "two-caps": ("    timeout-minutes: 10\n", "    timeout-minutes: 10\n    timeout-minutes: 9\n"),
    "matrix": (
        "    timeout-minutes: 10\n",
        "    timeout-minutes: 10\n    strategy:\n      matrix:\n        shard: [1, 2, 3]\n",
    ),
    "keeps-old-runs": ("cancel-in-progress: true", "cancel-in-progress: false"),
    "shared-group": ("group: light-${{ github.event.pull_request.number }}", "group: light"),
    "second-job": ("    steps:\n", "    steps:\n      - run: x\n  other:\n    steps:\n"),
    "top-level-env": ("permissions:\n", "env:\n  X: '1'\npermissions:\n"),
    "upload": ("      - name: Unit tests\n", "      - uses: actions/upload-artifact@x\n"),
    "cache": ("      - name: Unit tests\n", "      - uses: actions/cache@x\n"),
    "engine-assets": (
        "      - name: Unit tests\n",
        "      - run: python tools/fetch_dev_binaries.py\n",
    ),
    "installer": ("      - name: Unit tests\n", "      - run: ./tools/test_installer.ps1\n"),
    "no-tests": ("--ignore=tests/integration", "--ignore=tests"),
    "one-more-left-out": (
        "-p no:cacheprovider",
        "-p no:cacheprovider --ignore=tests/unit/test_x.py",
    ),
    "another-left-out": ("--ignore=tests/publication", "--ignore=tests/addons"),
    "deselected": ("-rs", "-rs --deselect tests/unit/test_x.py::test_y"),
    "filtered": ("-rs", "-rs -k light"),
    "second-pytest": (
        "      - name: Unit tests\n",
        "      - run: python -m pytest -q tests/unit\n",
    ),
}


@pytest.mark.parametrize("damage", sorted(LIGHT_DAMAGE))
def test_the_light_check_refuses_every_widening(tmp_path, damage):
    old, new = LIGHT_DAMAGE[damage]
    assert old in LIGHT_TEXT
    text = LIGHT_TEXT.replace(old, new, 1)
    assert check_light(text)
    assert check(workflows(tmp_path, text))

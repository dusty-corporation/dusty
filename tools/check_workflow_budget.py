"""Fail closed if automatic private workflows can run expensive jobs or uploads.

Every job in every workflow runs only in the public repository or when dispatched
by hand, except one: the light check in light.yml, which runs on pull requests
in the private repository and is held to exactly the shape checked below. The
public tree leaves light.yml out, and a tree without it has no automatic
private job at all.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FULL = "github.event.repository.private == false || github.event_name == 'workflow_dispatch'"
PUBLIC_ONLY = "github.event.repository.private == false"
PULL_REQUEST = "github.event.repository.private == true && github.event_name == 'pull_request'"
LIGHT = "light.yml"
LIGHT_CAP_MINUTES = 15
LIGHT_KEYS = ["name", "on", "permissions", "jobs"]
LIGHT_ON = "  pull_request:\n    types: [opened, synchronize, reopened]\n"
LIGHT_PERMISSIONS = "  contents: read\n"
LIGHT_CONCURRENCY = (
    "    concurrency:\n"
    "      group: light-${{ github.event.pull_request.number }}\n"
    "      cancel-in-progress: true\n"
)
# The light job's whole test selection, held exactly: no other test may be left out.
LIGHT_TESTS = (
    "pytest -q tests --ignore=tests/integration --ignore=tests/publication "
    "--ignore=tests/unit/test_edition_lock.py -p no:cacheprovider"
)
LIGHT_SELECTION = ("--ignore", "--deselect", " -k ", " -m ", "--lf", "--last-failed", "--co")
HEAVY = (
    "upload-artifact",
    "actions/cache",
    "fetch_dev_binaries",
    "measure_coverage",
    "build_bundle",
    "build_installer",
    "test_installer.ps1",
    "test_network_isolation",
    "test_model_download_isolation",
    "capture_review_pages",
    "DUSTY_WER_ACCEPTANCE",
)


def jobs(text: str) -> dict[str, str]:
    section = text.split("\njobs:\n", 1)[1]
    return dict(re.findall(r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:|\Z)", section, re.M | re.S))


def condition(job: str) -> str:
    match = re.search(r"^    if: (.+)$", job, re.M)
    return match[1] if match else ""


def top_level(text: str) -> dict[str, str]:
    """Each top-level key with the indented lines under it, without comments or blank lines."""
    blocks: dict[str, str] = {}
    key = None
    for line in text.splitlines(keepends=True):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            key = line.split(":", 1)[0].strip()
            blocks[key] = ""
        elif key is not None:
            blocks[key] += line
    return blocks


def enabled(expression: str, private: bool, event: str) -> bool:
    """Only the three approved expressions are accepted, no arbitrary evaluator."""
    if expression == FULL:
        return not private or event == "workflow_dispatch"
    if expression == PUBLIC_ONLY:
        return not private
    if expression == PULL_REQUEST:
        return private and event == "pull_request"
    raise ValueError("Unapproved workflow visibility condition")


def check_light(text: str) -> list[str]:
    """light.yml: pull requests only, one capped Windows job, read-only, nothing heavy."""
    findings = []
    blocks = top_level(text)
    if list(blocks) != LIGHT_KEYS:
        findings.append("Light check has unexpected top-level keys")
    if blocks.get("on") != LIGHT_ON:
        findings.append("Light check must run on pull requests only")
    if blocks.get("permissions") != LIGHT_PERMISSIONS:
        findings.append("Light check must have read-only contents access")
    actual = jobs(text) if "\njobs:\n" in text else {}
    if set(actual) != {"light"}:
        findings.append("Light check must have exactly one job, light")
    job = actual.get("light", "")
    if condition(job) != PULL_REQUEST:
        findings.append("Visibility guard mismatch: light.yml/light")
    if not re.search(r"^    runs-on: windows-latest$", job, re.M):
        findings.append("Light check must run on windows-latest")
    cap = re.findall(r"^    timeout-minutes: (\d+)$", job, re.M)
    if len(cap) != 1 or not 0 < int(cap[0]) <= LIGHT_CAP_MINUTES:
        findings.append(f"Light check needs a timeout of at most {LIGHT_CAP_MINUTES} minutes")
    if LIGHT_CONCURRENCY not in job:
        findings.append("Light check must cancel a superseded run of the same pull request")
    if re.search(r"^\s+(strategy|matrix):", job, re.M):
        findings.append("Light check must not multiply its job with a strategy or matrix")
    if re.search(r"^\s+permissions:", job, re.M) or "secrets." in text:
        findings.append("Light check must not widen its access")
    for forbidden in HEAVY:
        if forbidden in text:
            findings.append(f"Light check contains {forbidden}")
    if job.count("pytest") != 1 or LIGHT_TESTS not in job:
        findings.append("Light check lacks unit tests or changes their selection")
    else:
        line = next(text for text in job.splitlines() if "pytest" in text)
        command = line[line.index("pytest") :] + " "
        if any(command.count(flag) != LIGHT_TESTS.count(flag) for flag in LIGHT_SELECTION):
            findings.append("Light check changes which unit tests run")
    return findings


def check(root: Path = ROOT) -> list[str]:
    findings = []
    directory = root / ".github/workflows"
    expected = {
        "ci.yml": dict.fromkeys(
            ("checks", "offline", "installer-upload-regression", "macos", "packaging-spike"),
            FULL,
        ),
        "release.yml": dict.fromkeys(("validate", "gates", "draft"), PUBLIC_ONLY),
        "native.yml": {"whisper": FULL},
        "native-macos.yml": {"engine": FULL},
        "ffmpeg.yml": {"ffmpeg": FULL},
        "models.yml": dict.fromkeys(("prepare", "convert", "manifest"), FULL),
    }
    actual_files = {p.name for p in directory.glob("*.yml")} | {
        p.name for p in directory.glob("*.yaml")
    }
    if LIGHT in actual_files:
        findings += check_light((directory / LIGHT).read_text(encoding="utf-8"))
    # Additional workflows may run only as public/manual heavy work. The
    # exported tree need not contain any private-only rehearsal workflow.
    for name in actual_files - set(expected) - {LIGHT}:
        actual = jobs((directory / name).read_text(encoding="utf-8"))
        if not actual or any(condition(body) != FULL for body in actual.values()):
            findings.append(f"Additional workflow lacks public/manual guards: {name}")
    for name, allowed in expected.items():
        file = directory / name
        if not file.exists():
            findings.append(f"Missing workflow: {name}")
            continue
        actual = jobs(file.read_text(encoding="utf-8"))
        if set(actual) != set(allowed):
            findings.append(f"Unexpected job set: {name}")
        for job, expression in allowed.items():
            if condition(actual.get(job, "")) != expression:
                findings.append(f"Visibility guard mismatch: {name}/{job}")
    return findings


if __name__ == "__main__":
    errors = check()
    print("\n".join(errors) if errors else "Workflow visibility/budget policy passed")
    raise SystemExit(bool(errors))

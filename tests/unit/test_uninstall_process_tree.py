"""Inno launcher completion must not imply post-uninstall worker completion."""

import base64
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TRACKER = ROOT / "tools" / "uninstall_process_tree.ps1"

# The macOS app has no uninstaller; removing Dusty.app runs no Dusty code.
WINDOWS_ONLY = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows-only: Inno uninstall process tracker in PowerShell (pwsh)",
)

# A script's own watchdog ends PowerShell this long after the script starts, writing its
# state first, so a stall is reported before the test's outer limit (20 s or 30 s).
WATCHDOG_MS = 18000


@dataclass
class Ran:
    returncode: int
    message: str  # the message of the error that ended the script, exactly; else "(none)"
    report: str  # both outputs, that message and the state file, for failure messages


@pytest.fixture(scope="session")
def tracker_assembly(tmp_path_factory) -> Path | None:
    """The tracker's C# compiled once for the test session, so each script loads it
    instead of compiling it again. Setup only: nothing asserted changes. None when that
    compile fails; each script then compiles for itself, as the tracker always can."""
    if sys.platform != "win32":
        return None
    text = TRACKER.read_text(encoding="utf-8")
    found = re.search(r"Add-Type -TypeDefinition @'\n(.*?)\n'@", text, re.S)
    if found is None:
        return None
    folder = tmp_path_factory.mktemp("tracker-assembly")
    source = folder / "tracker.cs"
    source.write_text(found.group(1), encoding="utf-8")
    assembly = folder / "tracker.dll"
    command = (
        f"Add-Type -Path '{source.as_posix()}' -OutputAssembly '{assembly.as_posix()}'"
        " -OutputType Library"
    )
    try:
        done = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", command],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return None
    return assembly if done.returncode == 0 and assembly.is_file() else None


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "(none)"


def _pwsh(tmp_path: Path, body: str, timeout: int, assembly: Path | None) -> Ran:
    """Run `body` after a prologue that keeps a state file (the phase reached, the seconds
    at each phase, the job's counts) and starts the watchdog. Output goes to files, never
    pipes, so only PowerShell itself is waited on. A run past `timeout` fails the test with
    both outputs and the state file.

    An error that ends `body` still ends the script, and its message goes to a file of its
    own first. Tests match that message, never PowerShell's display of it: the display
    wraps the message at a point that moves with its length, process ids included."""
    script, state = tmp_path / "script.ps1", tmp_path / "state.txt"
    out, err, message = tmp_path / "out.txt", tmp_path / "err.txt", tmp_path / "message.txt"
    load = f"Add-Type -Path '{assembly.as_posix()}'\n" if assembly else ""
    script.write_text(
        f"""
$ErrorActionPreference='Stop'
$clock=[Diagnostics.Stopwatch]::StartNew()
$state='{state.as_posix()}'
$times=[ordered]@{{}}
$tracker=$null
function Note-State([string]$phase) {{
 $times[$phase]=[math]::Round($clock.Elapsed.TotalSeconds,2)
 $lines=@("phase: $phase") + @($times.Keys | ForEach-Object {{ "$_ at $($times[$_]) s" }})
 if($tracker) {{
  try {{ $lines += $tracker.Job.Counts() }} catch {{ $lines += 'counts unreadable' }}
 }}
 # The state file is for diagnosis only: failing to write it never fails a test.
 try {{ Set-Content -LiteralPath $state -Value $lines -Encoding utf8 }} catch {{ }}
}}
Note-State 'started'
{load}. '{TRACKER.as_posix()}'
Note-State 'loaded'
$left=[math]::Max(1, {WATCHDOG_MS} - [int]$clock.ElapsedMilliseconds)
[DustyUninstallWatchdog]::Start($left, $state)
try {{
{body}
}} catch {{
 [IO.File]::WriteAllText('{message.as_posix()}', $_.Exception.Message)
 throw
}}
""",
        encoding="utf-8",
    )
    with out.open("wb") as stdout, err.open("wb") as stderr:
        try:
            done = subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(script)],
                stdout=stdout,
                stderr=stderr,
                timeout=timeout,
            )
            code: int | None = done.returncode
        except subprocess.TimeoutExpired:
            code = None
    report = "\n".join(f"--- {path.name}\n{_read(path)}" for path in (out, err, message, state))
    if code is None:
        pytest.fail(f"PowerShell passed the test's {timeout} s limit\n{report}")
    return Ran(code, _read(message), report)


def _run_tracked(
    tmp_path: Path,
    launcher: str,
    assembly: Path | None,
    tracker_options: str = "",
    windowed: bool = False,
    after: str = "",
) -> None:
    """Have the tracker start `launcher` (Python code, given the worker's code as
    SLEEPER) with the venv's own interpreter, a launcher stub that starts the real
    interpreter at once. The worker writes its own process id, finishes 1.5 s after its
    start, and writes a marker; the tracker must wait for it and hold that very process.

    With `windowed`, every process is the windowed interpreter (pythonw), so the tree has
    no console and no console host, as the real uninstaller has none. `after` runs once
    the worker is held, before the tracker is closed."""
    marker = tmp_path / "worker-completed"
    pid_file = tmp_path / "worker-pid"
    worker = (
        "import os, time; from pathlib import Path; "
        f"Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(1.5); "
        f"Path({str(marker)!r}).write_bytes(b'complete')"
    )
    program = Path(sys.executable)
    if windowed:
        program = program.with_name("pythonw.exe")
        assert program.is_file(), f"no windowed interpreter beside {sys.executable}"
    encoded = base64.b64encode(f"SLEEPER = {worker!r}\n{launcher}".encode()).decode()
    result = _pwsh(
        tmp_path,
        f"""
$arguments=@('-c', "import base64; exec(base64.b64decode('{encoded}'))")
$tracker=New-UninstallTracker '{program.as_posix()}' $arguments -NoWindow {tracker_options}
Note-State 'tracker made'
$names=@{{}}
function Note-Names {{
 foreach($id in @($tracker.Children.Keys)) {{
  if(-not $names.ContainsKey($id)) {{
   try {{ $names[$id]=$tracker.Children[$id].Process.ProcessName }} catch {{ $names[$id]='(gone)' }}
  }}
 }}
}}
$deadline=[datetime]::UtcNow.AddSeconds(10)
try {{
 while(Update-UninstallTracker $tracker) {{
  Note-Names
  Note-State 'waiting'
  if([datetime]::UtcNow -ge $deadline) {{
   throw "worker deadline; $(Get-UninstallTrackerHeld $tracker)"
  }}
  Start-Sleep -Milliseconds 20
 }}
 Note-State 'settled'
 Note-Names
 Assert-UninstallTrackerExit $tracker 0
 if(-not(Test-Path -LiteralPath '{marker.as_posix()}')) {{throw 'returned before actual worker'}}
 $workerId=[int](Get-Content -LiteralPath '{pid_file.as_posix()}')
 if(-not $tracker.Children.ContainsKey($workerId)) {{
  $held=($names.Values | Sort-Object) -join ', '
  $count=$tracker.Children.Count
  throw "worker was not tracked; the tracker held ${{count}}: $held; $($tracker.Job.Counts())"
 }}
{after}}} finally {{Note-State 'closing'; Close-UninstallTracker $tracker; Note-State 'closed'}}
""",
        20,
        assembly,
    )
    assert result.returncode == 0, result.report
    assert marker.read_bytes() == b"complete"


@WINDOWS_ONLY
def test_uninstall_tracker_waits_for_a_worker_after_its_launcher_exits(tmp_path, tracker_assembly):
    _run_tracked(
        tmp_path,
        "import subprocess,sys,time\n"
        "subprocess.Popen([sys.executable,'-c',SLEEPER]); time.sleep(0.1)",
        tracker_assembly,
    )
    for name in ("test_installer.ps1", "test_uninstall_ui.ps1"):
        text = (ROOT / "tools" / name).read_text(encoding="utf-8")
        assert "Update-UninstallTracker" in text and "Assert-UninstallTrackerExit" in text


@WINDOWS_ONLY
def test_uninstall_tracker_finds_a_worker_whose_middle_process_is_gone_before_discovery(
    tmp_path, tracker_assembly
):
    """A slow first process query (seconds on a cold runner) must not lose the worker.
    The launcher starts a middle process and waits for it; the middle process starts
    the worker and exits at once. The first discovery waits until the launcher has
    exited, so the launcher and the middle process are both gone before it."""
    middle = "import subprocess,sys\nsubprocess.Popen([sys.executable,'-c',SLEEPER])"
    _run_tracked(
        tmp_path,
        "import subprocess,sys\n"
        f"middle = 'SLEEPER = ' + repr(SLEEPER) + '\\n' + {middle!r}\n"
        "subprocess.Popen([sys.executable,'-c',middle]).wait()",
        tracker_assembly,
        "-DiscoverAfterRootExit",
    )


@WINDOWS_ONLY
def test_uninstall_tracker_finds_such_a_worker_with_no_console_in_the_tree(
    tmp_path, tracker_assembly
):
    """The same chain with the windowed interpreter: no console and no console host, as
    the real uninstaller has none, so nothing but the tracker's own discovery can hold
    the worker."""
    middle = "import subprocess,sys\nsubprocess.Popen([sys.executable,'-c',SLEEPER])"
    _run_tracked(
        tmp_path,
        "import subprocess,sys\n"
        f"middle = 'SLEEPER = ' + repr(SLEEPER) + '\\n' + {middle!r}\n"
        "subprocess.Popen([sys.executable,'-c',middle]).wait()",
        tracker_assembly,
        "-DiscoverAfterRootExit",
        windowed=True,
    )


@WINDOWS_ONLY
def test_a_lost_message_never_holds_the_wait(tmp_path, tracker_assembly):
    """Microsoft does not guarantee the job's messages. With every "new process" message
    read but none recorded, the wait must still end in time, and the worker must still be
    held by its own process id, found through the job's process id list alone."""
    _run_tracked(
        tmp_path,
        "import subprocess,sys,time\n"
        "subprocess.Popen([sys.executable,'-c',SLEEPER]); time.sleep(0.1)",
        tracker_assembly,
        "-DropMessagesForTest",
        after=(
            " if($tracker.Job.RecordedFromMessages -ne 0) {throw 'a message was recorded'}\n"
            " if($tracker.Job.RecordedFromList -lt 1) {throw 'nothing came from the list'}\n"
        ),
    )


def test_the_installer_scripts_never_use_the_test_only_switches():
    """-DiscoverAfterRootExit stands in for a slow first query, and -DropMessagesForTest
    for lost messages, in tests only."""
    tracker = TRACKER.read_text(encoding="utf-8")
    for switch in ("DiscoverAfterRootExit", "DropMessagesForTest"):
        for name in ("test_installer.ps1", "test_uninstall_ui.ps1"):
            text = (ROOT / "tools" / name).read_text(encoding="utf-8")
            assert switch not in text, (name, switch)
        assert switch in tracker


def _powershell(tmp_path: Path, launcher: str, body: str, assembly: Path | None) -> Ran:
    """Run `body` (PowerShell) with $program (the venv's own interpreter) and $arguments
    (running `launcher`, Python code) set; the body makes $tracker from them, and the
    tracker is always closed."""
    encoded = base64.b64encode(launcher.encode()).decode()
    return _pwsh(
        tmp_path,
        f"""
$program='{Path(sys.executable).as_posix()}'
$arguments=@('-c', "import base64; exec(base64.b64decode('{encoded}'))")
try {{
{body}
}} finally {{
 if($tracker) {{Note-State 'closing'; Close-UninstallTracker $tracker; Note-State 'closed'}}
}}
""",
        30,
        assembly,
    )


WAIT = """
 Note-State 'tracker made'
 $deadline=[datetime]::UtcNow.AddSeconds(10)
 while(Update-UninstallTracker $tracker) {
  Note-State 'waiting'
  if([datetime]::UtcNow -ge $deadline) {
   throw "worker deadline; $(Get-UninstallTrackerHeld $tracker)"
  }
  Start-Sleep -Milliseconds 20
 }
 Note-State 'settled'
"""


def _uninstall_worker(tmp_path: Path) -> Path:
    """A program whose image is named as Inno's worker is: a copy of Windows' own
    command interpreter, which runs from any folder."""
    worker = tmp_path / "_unins.tmp"
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", worker)
    return worker


@WINDOWS_ONLY
def test_a_failures_message_is_read_whole_however_long_it_is(tmp_path, tracker_assembly):
    """Far longer than any line of PowerShell's display, which would wrap it."""
    result = _pwsh(tmp_path, "throw ('held one; ' * 60 + 'job counted')", 20, tracker_assembly)
    assert result.returncode != 0, result.report
    assert result.message == "held one; " * 60 + "job counted", result.report


@WINDOWS_ONLY
def test_an_expected_worker_that_never_started_fails_the_assertion(tmp_path, tracker_assembly):
    result = _powershell(
        tmp_path,
        "import time; time.sleep(0.2)",
        "$tracker=New-UninstallTracker $program $arguments -NoWindow -WorkerExpected\n"
        + WAIT
        + " Assert-UninstallTrackerExit $tracker 0\n",
        tracker_assembly,
    )
    assert result.returncode != 0
    assert "Uninstall worker expected but none started" in result.message, result.report
    assert "job counted" in result.message, result.report


@WINDOWS_ONLY
@pytest.mark.parametrize("code", [0, 3])
def test_the_workers_own_exit_code_is_checked(tmp_path, code, tracker_assembly):
    worker = _uninstall_worker(tmp_path)
    result = _powershell(
        tmp_path,
        f"import subprocess, time; subprocess.Popen([{str(worker)!r}, '/c', "
        f"'ping -n 2 127.0.0.1 >nul & exit {code}']); "
        "time.sleep(0.2)",
        "$tracker=New-UninstallTracker $program $arguments -NoWindow -WorkerExpected\n"
        + WAIT
        + " Assert-UninstallTrackerExit $tracker 0\n"
        + " if(@($tracker.Children.Values | Where-Object { $_.Worker }).Count -ne 1)"
        + " {throw 'worker not recognised'}\n",
        tracker_assembly,
    )
    if code == 0:
        assert result.returncode == 0, result.report
    else:
        assert result.returncode != 0
        assert "Actual uninstall worker exit code mismatch" in result.message, result.report


@WINDOWS_ONLY
def test_close_ends_the_tree_that_is_still_running(tmp_path, tracker_assembly):
    pid_file = tmp_path / "sleeper-pid"
    sleeper = (
        "import os, time; from pathlib import Path; "
        f"Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )
    result = _powershell(
        tmp_path,
        f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {sleeper!r}])",
        "$tracker=New-UninstallTracker $program $arguments -NoWindow\n"
        f" $deadline=[datetime]::UtcNow.AddSeconds(10)\n"
        f" while(-not(Test-Path -LiteralPath '{pid_file.as_posix()}')) {{\n"
        "  if([datetime]::UtcNow -ge $deadline) {throw 'sleeper did not start'}\n"
        "  Start-Sleep -Milliseconds 20\n"
        " }\n"
        f" $sleeperId=[int](Get-Content -LiteralPath '{pid_file.as_posix()}')\n"
        " Close-UninstallTracker $tracker\n"
        " $gone=[datetime]::UtcNow.AddSeconds(5)\n"
        " while(Get-Process -Id $sleeperId -ErrorAction SilentlyContinue) {\n"
        "  if([datetime]::UtcNow -ge $gone) {throw 'Close left the tree running'}\n"
        "  Start-Sleep -Milliseconds 50\n"
        " }\n",
        tracker_assembly,
    )
    assert result.returncode == 0, result.report


@WINDOWS_ONLY
def test_a_launcher_that_cannot_start_fails_the_tracker_loudly(tmp_path):
    """A failed start fails the tracker's creation with the step and the Windows error
    number (2: the file was not found); nothing is left to close. This test compiles the
    tracker in its own script, as the installer scripts do, so that path stays tested."""
    result = _powershell(
        tmp_path,
        "",
        "$tracker=New-UninstallTracker ($program + '.missing') $arguments -NoWindow\n",
        None,
    )
    assert result.returncode != 0
    assert "CreateProcess for the launcher failed, Windows error 2" in result.message, result.report

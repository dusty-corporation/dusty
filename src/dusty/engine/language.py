"""Find the spoken language from the first speech, before transcription (ADR 0049).

whisper.cpp's "auto" listens to the first 30 seconds of whatever audio it is given, so a
recording that opens with silence or room noise can be taken for another language. The
probe gives the shipped engine program only the start of the decoded audio, with the shipped
voice detector on, and asks for the language alone (``-dl``). The engine then detects on
the first 30 seconds of speech. The file is then transcribed in that language.

The probe never fails a file: any failure, time limit, cancel, missing speech or unknown
code returns None, and the caller runs as before, on automatic detection.
"""

import re
import time
import wave
from collections.abc import Callable
from pathlib import Path

from dusty.core.languages import LANGUAGE_CODES
from dusty.core.types import Cancellation, EngineBackend

# The probe hears the first PIECE_SEC of the decoded audio. Its cost does not grow with
# the recording's length. More pieces could be added (ADR 0049 measured three); one is
# shipped.
PIECE_SEC = 600
# A file this short already fits the engine's own 30-second window, so it is not probed.
SHORTEST_PROBED_SEC = 30.0
# The longest one probe may take; it took 6.6 s at most on an M2's processor.
PROBE_LIMIT_SEC = 300.0
# The engine's line when it has detected a language (whisper.cpp d1be6fd, src/whisper.cpp).
_DETECTED = re.compile(r"auto-detected language: ([a-z]{2,3}) \(p = [0-9.]+\)")


def should_probe(*, language: str, vad: bool, duration_sec: float) -> bool:
    """Probe only where the engine would otherwise detect on the file's first 30 seconds.

    An English-only model is never probed either; the caller checks that.
    """
    return language == "auto" and not vad and duration_sec > SHORTEST_PROBED_SEC


def write_piece(wav: Path, piece: Path, start_sec: float = 0.0) -> bool:
    """Copy PIECE_SEC of ``wav`` from ``start_sec`` into ``piece``.

    False when nothing is left from there, or the audio cannot be read or written.
    """
    try:
        with wave.open(str(wav), "rb") as reader:
            rate = reader.getframerate()
            first = int(start_sec * rate)
            if first >= reader.getnframes():
                return False
            reader.setpos(first)
            frames = reader.readframes(int(PIECE_SEC * rate))
            params = reader.getparams()
        if not frames:
            return False
        with wave.open(str(piece), "wb") as writer:
            writer.setparams(params)
            writer.writeframes(frames)
    except (OSError, EOFError, wave.Error):
        # A part written before the failure is this function's own; it is not kept.
        try:
            piece.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    return True


def probe_language(
    executable: Path,
    model: Path,
    vad_model: Path,
    piece: Path,
    *,
    threads: int,
    backend: EngineBackend,
    cancel: Cancellation | None = None,
    runner: Callable | None = None,
    timeout_sec: float = PROBE_LIMIT_SEC,
) -> str | None:
    """The language the engine program detects in ``piece``, or None if it gives none Dusty offers.

    The language is read from the engine's own "auto-detected language" line. Its JSON is
    not used: with no speech in the piece the engine skips detection, yet its JSON still
    names English, the default. The line is read in memory and never kept or logged.
    """
    from .progress import ProgressState
    from .whisper import EngineError, _MetalStop, check_engine_run

    if runner is None:
        from .whisper import run_job_process

        runner = run_job_process
    args = [
        str(executable.resolve()),
        "-m",
        str(model),
        "-f",
        str(piece),
        "-l",
        "auto",
        "-dl",
        "--vad",
        "-vm",
        str(vad_model),
        "-t",
        str(threads),
    ]
    if backend == "cpu":
        args.append("-ng")
    # The engine's lines go through the same reader as a transcription's, so the probe
    # is held to the same checks: a GPU it cannot use, a failed Metal command or the
    # wrong backend give no language.
    state = ProgressState(started_at=time.monotonic())
    found: list[str] = []

    def read(line: str) -> None:
        state.feed(line)
        match = _DETECTED.search(line)
        if match:
            found.append(match.group(1))

    try:
        result = runner(
            args,
            on_stderr=read,
            cancel=_MetalStop(state, cancel) if backend == "metal" else cancel,
            timeout_sec=timeout_sec,
        )
    except (OSError, ValueError):
        # A program that cannot start, or one the runner does not approve.
        return None
    try:
        check_engine_run(result, state, backend, cancel)
    except EngineError:
        return None
    if cancel is not None and cancel.is_set():
        return None
    if len(found) != 1 or found[0] not in LANGUAGE_CODES:
        return None
    return found[0]

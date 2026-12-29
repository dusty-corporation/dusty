"""The log keeps an extension's registered lines, and nothing looser (ADR 0040, amendment
of 2026-11-24). Through configure_logger's real file handler and filter, reading
dusty.log back, with a made-up extension, so this runs in public Dusty too."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from dusty import extensions
from dusty.extensions import (
    LOG_DECIMAL,
    LOG_INTEGER,
    Engine,
    Extensions,
    LogLine,
    LogValue,
    Stage,
    StageFailed,
)
from dusty.privacy.logging import FREE_REASONS, configure_logger
from dusty.queue.coordinator import failure_code

JOB = "12345678-1234-1234-1234-123456789abc"


@pytest.fixture(autouse=True)
def dusty_logger_restored():
    """configure_logger turns off propagation and adds a file handler to the "dusty"
    logger; put both back, so tests that read caplog later still see records."""
    logger = logging.getLogger("dusty")
    propagate, handlers, level = logger.propagate, list(logger.handlers), logger.level
    yield
    for handler in list(logger.handlers):
        if handler not in handlers:
            logger.removeHandler(handler)
            handler.close()
    for handler in handlers:
        if handler not in logger.handlers:
            logger.addHandler(handler)
    logger.propagate, logger.level = propagate, level


def notes_extension() -> Extensions:
    """A stage "notes", an engine "echo", one failure code and one line of its own."""
    return Extensions(
        stages=[Stage("notes", "Noting", "Done without notes", lambda given: given.transcript)],
        engines=[Engine("echo", False, "Done with the default engine", lambda given: None)],
        log_reasons=["notes_exit"],
        log_lines=[
            LogLine(
                (
                    ("notes_count", LogValue(number=LOG_INTEGER)),
                    ("notes_mode", LogValue(codes=("fast", "slow-down"))),
                    ("notes_peak", LogValue(number=LOG_DECIMAL, codes=("none",))),
                )
            )
        ],
    )


def logged(tmp_path: Path, *messages: str) -> list[str]:
    """The messages dusty.log holds after logging these, in order."""
    logger = configure_logger(tmp_path)
    for message in messages:
        logger.warning(message)
    for handler in logger.handlers:
        handler.flush()
    log = tmp_path / "logs/dusty.log"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [line.split(" ", 2)[2] for line in lines]


THE_COORDINATORS_LINES = [
    f"job_id={JOB} stage_skipped stage=notes reason=unsupported",
    f"job_id={JOB} stage_failed stage=notes reason=model_missing",
    f"job_id={JOB} stage_failed stage=notes reason=model_corrupt",
    f"job_id={JOB} stage_failed stage=notes reason=notes_exit",
    f"job_id={JOB} stage_failed stage=notes reason=notes_exit exit_code=5",
    f"job_id={JOB} stage=notes stage_sec=3.210",
    f"job_id={JOB} engine_skipped engine=echo reason=unsupported",
    f"job_id={JOB} engine_failed engine=echo reason=model_missing",
    f"job_id={JOB} engine_failed engine=echo reason=out_of_memory",
    f"job_id={JOB} engine_failed engine=echo reason=os_error",
    f"job_id={JOB} engine_failed engine=echo reason=unexpected",
    f"job_id={JOB} engine_failed engine=echo reason=notes_exit exit_code=-1073741819",
    f"job_id={JOB} engine=echo backend=vulkan engine_sec=12.345",
    f"job_id={JOB} engine=echo backend=cpu engine_sec=0.000",
    f"job_id={JOB} engine=echo backend=metal engine_sec=7.5",
]


def test_the_coordinators_lines_for_a_registered_stage_and_engine_reach_the_log(
    tmp_path,
) -> None:
    with extensions.use(notes_extension()):
        assert logged(tmp_path, *THE_COORDINATORS_LINES) == THE_COORDINATORS_LINES


def test_the_extensions_own_line_reaches_the_log_with_its_values_only(tmp_path) -> None:
    kept = [
        f"job_id={JOB} notes_count=3 notes_mode=slow-down notes_peak=1.5",
        f"job_id={JOB} notes_count=0 notes_mode=fast notes_peak=none",
        f"job_id={JOB} notes_count=-2 notes_mode=fast notes_peak=12",
    ]
    dropped = [
        # A well-formed code outside the registered tuple.
        f"job_id={JOB} notes_count=3 notes_mode=medium notes_peak=1.5",
        f"job_id={JOB} notes_count=3 notes_mode=fast notes_peak=auto",
        # Numbers of the wrong kind, a field missing, out of order, or one more.
        f"job_id={JOB} notes_count=3.5 notes_mode=fast notes_peak=1.5",
        f"job_id={JOB} notes_count=3 notes_mode=fast notes_peak=-1.5",
        f"job_id={JOB} notes_count=3 notes_mode=fast",
        f"job_id={JOB} notes_mode=fast notes_count=3 notes_peak=1.5",
        f"job_id={JOB} notes_count=3 notes_mode=fast notes_peak=1.5 status=done",
        f"job_id={JOB} notes_count=3 notes_mode=fast notes_peak=1.5 ",
        # Text, a path, or no job id.
        f"job_id={JOB} notes_count=3 notes_mode=fast notes_peak=1.5 CANARYMEDTERM",
        f"job_id={JOB} notes_count=3 notes_mode=/Users/private/a.wav notes_peak=1.5",
        "notes_count=3 notes_mode=fast notes_peak=1.5",
    ]
    with extensions.use(notes_extension()):
        assert logged(tmp_path, *dropped, *kept) == kept


def test_well_formed_values_the_extension_did_not_register_are_dropped(tmp_path) -> None:
    dropped = [
        f"job_id={JOB} stage_failed stage=other reason=model_missing",
        f"job_id={JOB} stage_failed stage=echo reason=model_missing",
        f"job_id={JOB} engine_failed engine=notes reason=model_missing",
        f"job_id={JOB} stage_failed stage=notes reason=memory_estimate",
        f"job_id={JOB} engine_failed engine=echo reason=RuntimeError",
        f"job_id={JOB} engine_failed engine=echo reason=engine missing",
        f"job_id={JOB} engine_failed engine=echo reason=notes_exit exit_code=five",
        f"job_id={JOB} engine_failed engine=echo reason=notes_exit exit_code=5 exit_code=6",
        f"job_id={JOB} engine=echo backend=cuda engine_sec=1.000",
        f"job_id={JOB} stage_skipped stage=notes reason=model_missing",
        f"job_id={JOB} stage=notes stage_sec=1.0 C:\\Users\\Jane\\clip.wav",
    ]
    with extensions.use(notes_extension()):
        assert logged(tmp_path, *dropped, "status=done") == ["status=done"]


def test_registrations_that_break_the_character_rules_are_ignored(tmp_path) -> None:
    broken = Extensions(
        stages=[Stage("Bad Key", "Noting", "Done without notes", lambda given: given.transcript)],
        engines=[Engine("echo.cli", False, "Done", lambda given: None)],
        log_reasons=["has space", "dot.code", "/path", "Upper"],
        log_lines=[
            LogLine((("Bad", LogValue(number=LOG_INTEGER)),)),
            LogLine((("slashed", LogValue(codes=("a/b",))),)),
            LogLine((("kindless", LogValue(number="float")),)),
            LogLine((("empty", LogValue()),)),
            LogLine(()),
            LogLine((("fine", LogValue(number=LOG_INTEGER)),)),
        ],
    )
    dropped = [
        f"job_id={JOB} stage_failed stage=Bad Key reason=model_missing",
        f"job_id={JOB} engine_failed engine=echo.cli reason=model_missing",
        f"job_id={JOB} Bad=3",
        f"job_id={JOB} slashed=a/b",
        f"job_id={JOB} kindless=1.5",
        f"job_id={JOB} empty=",
        f"job_id={JOB} ",
    ]
    with extensions.use(broken):
        assert logged(tmp_path, *dropped, f"job_id={JOB} fine=3") == [f"job_id={JOB} fine=3"]


def test_what_is_registered_after_the_rules_are_read_is_not_logged(tmp_path) -> None:
    with extensions.use(notes_extension()) as chosen:
        chosen.log_reasons.append("late_code")
        chosen.log_lines.append(LogLine((("late", LogValue(number=LOG_INTEGER)),)))
        chosen.stages.append(Stage("later", "Later", "Done", lambda given: given.transcript))
        kept = f"job_id={JOB} stage_failed stage=notes reason=notes_exit"
        assert logged(
            tmp_path,
            f"job_id={JOB} stage_failed stage=notes reason=late_code",
            f"job_id={JOB} late=3",
            f"job_id={JOB} stage=later stage_sec=1.000",
            kept,
        ) == [kept]


def test_the_loaded_extension_is_read_once_when_it_loads(tmp_path, monkeypatch) -> None:
    def register(found: Extensions) -> None:
        found.stages.extend(notes_extension().stages)

    monkeypatch.setattr(extensions, "_package", lambda: SimpleNamespace(register=register))
    extensions.loaded.cache_clear()
    extensions._loaded_rules.clear()
    line = f"job_id={JOB} stage=notes stage_sec=1.000"
    late = f"job_id={JOB} stage_failed stage=notes reason=late_code"
    try:
        # Before the extension loads, only Dusty's own lines are kept.
        assert logged(tmp_path / "before", line) == []
        extensions.loaded().log_reasons.append("late_code")
        assert logged(tmp_path / "after", late, line) == [line]
    finally:
        extensions.loaded.cache_clear()
        extensions._loaded_rules.clear()


def test_public_dusty_logs_exactly_its_own_lines(tmp_path) -> None:
    own = [
        f"job_id={JOB} status=done",
        f"job_id={JOB} model=small backend=vulkan decode_sec=1.000 process_sec=2.000",
        f"job_id={JOB} timing_encode_ms=1.000",
        "network_blocked event=socket.connect",
        "POWER_ACQUIRE_FAILED",
        "work_cleanup=preserved",
    ]
    with extensions.use(Extensions()):
        assert logged(tmp_path, *THE_COORDINATORS_LINES, *own) == own


@pytest.mark.parametrize(
    ("raised", "code"),
    [
        (StageFailed("notes_exit"), "notes_exit"),
        (StageFailed("notes_exit", exit_code=3), "notes_exit"),
        (MemoryError(), "out_of_memory"),
        (OSError("C:\\Users\\Jane\\clip.wav"), "os_error"),
        (FileNotFoundError("/Users/private/recording.wav"), "os_error"),
        (PermissionError(), "os_error"),
        (RuntimeError("Echo could not read /Users/private/recording.wav"), "unexpected"),
        (ValueError(), "unexpected"),
    ],
)
def test_an_engines_failure_is_logged_by_a_fixed_code(raised, code) -> None:
    assert failure_code(raised) == code
    assert code in FREE_REASONS or code == "notes_exit"


def test_the_filter_reads_rules_without_loading_the_extension(monkeypatch) -> None:
    """A log line before the extension loads does not import it from inside logging."""

    def refuse() -> None:
        raise AssertionError("the filter must not load the extension")

    monkeypatch.setattr(extensions, "_loaded_rules", [])
    monkeypatch.setattr(extensions, "loaded", refuse)
    from dusty.privacy.logging import RedactionFilter

    record = logging.LogRecord("dusty", logging.INFO, "", 0, "status=done", (), None)
    other = logging.LogRecord("dusty", logging.INFO, "", 0, f"job_id={JOB} a=1", (), None)
    assert RedactionFilter().filter(record) and not RedactionFilter().filter(other)

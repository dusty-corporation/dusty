"""Write small, numeric and enumerated diagnostics without user content."""

from __future__ import annotations

import logging
import re
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dusty.extensions import LogRules, LogValue

_PATH = re.compile(r"(?i)(?:[a-z]:\\|/users/|/home/|\\users\\|\\onedrive\\)")
_FIELDS = re.compile(
    r"^(?:job_id=[0-9a-f-]{36}|status=(?:queued|preflight|decoding|transcribing|"
    r"exporting|done|failed|cancelled|skipped)|model=(?:tiny|small|small\.en|medium|"
    r"large-v3-turbo-q8_0)|backend=(?:cpu|vulkan|metal)|(?:decode_sec|process_sec|"
    r"first_progress_sec|timing_[a-z]+_ms)=[0-9.]+|engine_bad_bytes=[0-9]+|"
    r"network_blocked event=socket\.[a-z_]+|work_cleanup=preserved|"
    r"POWER_ACQUIRE_FAILED|POWER_RELEASE_FAILED|"
    r"download_failure step=next_file class=(?:ProcessError|ProcessStartError) "
    r"winerror=0 code=(?:IO|PROTOCOL) exit_code=(?:none|-?[0-9]+))"
    r"(?: (?:job_id=[0-9a-f-]{36}|status=(?:queued|preflight|decoding|transcribing|"
    r"exporting|done|failed|cancelled|skipped)|model=(?:tiny|small|small\.en|medium|"
    r"large-v3-turbo-q8_0)|backend=(?:cpu|vulkan|metal)|(?:decode_sec|process_sec|"
    r"first_progress_sec|timing_[a-z]+_ms)=[0-9.]+|engine_bad_bytes=[0-9]+))*$"
)


# An extension's lines (ADR 0040, amendment of 2026-11-24). Keys, codes and option keys
# that break these character rules are ignored, so no space, path separator or dot can
# be logged through them; numbers are plain digits.
_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
_CODE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_JOB = r"job_id=[0-9a-f-]{36}"
_INTEGER = r"-?[0-9]{1,20}"
_DECIMAL = r"[0-9]{1,15}(?:\.[0-9]{1,6})?"
# Failure codes of Dusty's own: a missing or damaged extension model, and an engine's
# exception other than StageFailed (queue/coordinator.py, failure_code).
FREE_REASONS = ("model_missing", "model_corrupt", "out_of_memory", "os_error", "unexpected")


def _codes(values: tuple[str, ...]) -> str | None:
    kept = sorted({value for value in values if _CODE.fullmatch(value)})
    return "(?:" + "|".join(re.escape(value) for value in kept) + ")" if kept else None


def _value(value: LogValue) -> str | None:
    from dusty.extensions import LOG_DECIMAL, LOG_INTEGER

    numbers = {"": None, LOG_INTEGER: _INTEGER, LOG_DECIMAL: _DECIMAL}
    if value.number not in numbers or not all(_CODE.fullmatch(c) for c in value.codes):
        return None
    parts = [part for part in (numbers[value.number], _codes(value.codes)) if part]
    return "(?:" + "|".join(parts) + ")" if parts else None


@cache
def _extension_lines(rules: LogRules) -> re.Pattern[str] | None:
    """Every line shape ``rules`` allow, as one pattern; None when they allow none."""
    shapes = []
    reasons = _codes(FREE_REASONS + rules.reasons)
    exit_code = rf"(?: exit_code={_INTEGER})?"
    stages, engines = _codes(rules.stages), _codes(rules.engines)
    if stages:
        shapes += [
            rf"stage_skipped stage={stages} reason=unsupported",
            rf"stage_failed stage={stages} reason={reasons}{exit_code}",
            rf"stage={stages} stage_sec={_DECIMAL}",
        ]
    if engines:
        shapes += [
            rf"engine_skipped engine={engines} reason=unsupported",
            rf"engine_failed engine={engines} reason={reasons}{exit_code}",
            rf"engine={engines} backend=(?:cpu|vulkan|metal) engine_sec={_DECIMAL}",
        ]
    for line in rules.lines:
        fields = [(key, _value(value)) for key, value in line.fields]
        if fields and all(_KEY.fullmatch(key) and value for key, value in fields):
            shapes.append(" ".join(f"{key}={value}" for key, value in fields))
    return re.compile(rf"^{_JOB} (?:{'|'.join(shapes)})$") if shapes else None


def _extension_line(message: str) -> bool:
    from dusty import extensions

    pattern = _extension_lines(extensions.log_rules())
    return pattern is not None and pattern.fullmatch(message) is not None


class RotatingFileHandler(logging.FileHandler):
    """Bound local files without importing logging.handlers' socket transports."""

    def __init__(self, filename: Path, *, maxBytes: int, backupCount: int, encoding: str):
        super().__init__(filename, encoding=encoding)
        self.maxBytes, self.backupCount = maxBytes, backupCount

    def emit(self, record: logging.LogRecord) -> None:
        if self.stream:
            self.stream.flush()
        path = Path(self.baseFilename)
        size = len((self.format(record) + self.terminator).encode(self.encoding or "utf-8"))
        if path.exists() and path.stat().st_size + size > self.maxBytes:
            if self.stream:
                self.stream.close()
            for index in range(self.backupCount - 1, 0, -1):
                previous = path.with_name(f"{path.name}.{index}")
                if previous.exists():
                    previous.replace(path.with_name(f"{path.name}.{index + 1}"))
            if self.backupCount:
                path.replace(path.with_name(f"{path.name}.1"))
            self.stream = self._open()
        super().emit(record)


class RedactionFilter(logging.Filter):
    """Drop messages with path shapes or arbitrary user-supplied characters.

    Kept are Dusty's own fixed fields, and the lines the loaded extension
    registered (``extensions.log_rules``); with no extension, only Dusty's own.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if _PATH.search(message):
            return False
        return bool(_FIELDS.fullmatch(message)) or _extension_line(message)


def configure_logger(user_dir: Path) -> logging.Logger:
    """Install one bounded, filtered file handler under the local app directory."""
    from dusty.work_area import linked, protected_paths

    logs = user_dir / "logs"
    logger = logging.getLogger("dusty")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    target = logs / "dusty.log"
    protected = protected_paths(user_dir)
    blocked = (
        linked(logs)
        or protected is None
        or any(p.is_relative_to(logs.resolve()) for p in protected)
    )
    for existing in list(logger.handlers):
        if isinstance(existing, logging.NullHandler) or (
            isinstance(existing, RotatingFileHandler)
            and (blocked or Path(existing.baseFilename) != target)
        ):
            logger.removeHandler(existing)
            existing.close()
    if blocked:
        logger.addHandler(logging.NullHandler())
        return logger
    logs.mkdir(parents=True, exist_ok=True)
    if not logger.handlers:
        handler = RotatingFileHandler(target, maxBytes=1024 * 1024, backupCount=4, encoding="utf-8")
        handler.addFilter(RedactionFilter())
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        logger.addHandler(handler)
    return logger

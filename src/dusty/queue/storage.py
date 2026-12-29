"""Schema-versioned atomic local batch storage and restart recovery."""

import json
import os
import tempfile
import time
from dataclasses import asdict, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from dusty.core import BatchOptions, FailureCode, Job, JobStatus
from dusty.core.types import MARKER_MINUTES_DEFAULT

if TYPE_CHECKING:
    from dusty.extensions import Extensions

_RETRY_SECONDS = 0.5
_RETRY_INTERVAL = 0.025
_RETRY_WINERRORS = frozenset({5, 32, 33})


class _MissingSettings(dict[str, Any]):
    """A defaults snapshot which must re-read before its first save."""


class _StateAppeared(Exception):
    """A concurrent writer won exclusive first publication."""


class StateSaveError(OSError):
    """Local application state could not be saved; transcript access is unrelated."""


def atomic_json(path: Path, value: object) -> None:
    try:
        _atomic_json(path, value)
    except OSError as error:
        raise StateSaveError("Local application state could not be saved") from error


def _atomic_json(path: Path, value: object, *, overwrite: bool = True) -> None:
    from dusty.work_area import linked

    if linked(path):
        raise OSError("Linked state file")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(suffix=".dusty-tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        deadline = time.monotonic() + _RETRY_SECONDS
        while True:
            try:
                if overwrite:
                    os.replace(temporary, path)
                else:
                    try:
                        if os.name == "nt":
                            os.rename(temporary, path)
                        else:
                            os.link(temporary, path)
                            temporary.unlink()
                    except FileExistsError as error:
                        raise _StateAppeared from error
                break
            except OSError as error:
                if (
                    getattr(error, "winerror", None) not in _RETRY_WINERRORS
                    or time.monotonic() >= deadline
                ):
                    raise StateSaveError("Local application state could not be saved") from error
                time.sleep(_RETRY_INTERVAL)
    finally:
        temporary.unlink(missing_ok=True)


def _read(path: Path) -> Any:
    # Proven absence is normal on a fresh profile, not a failed file read. A
    # missing settings snapshot may only create the final file exclusively.
    # If this metadata check races a replace, that exclusive publish cannot
    # overwrite the concurrent writer. Actual read errors below still retry.
    try:
        if not path.exists():
            return None
    except OSError:
        pass  # No proof of absence; use the bounded read-error policy.
    deadline = time.monotonic() + _RETRY_SECONDS
    while True:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except OSError as error:
            missing = isinstance(error, FileNotFoundError)
            if not missing and getattr(error, "winerror", None) not in _RETRY_WINERRORS:
                raise
            if time.monotonic() >= deadline:
                if missing:
                    return None
                raise
            time.sleep(_RETRY_INTERVAL)
        except ValueError:
            suffix = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
            path.rename(path.with_name(path.name + ".corrupt-" + suffix))
            return None


def _options_dict(options: BatchOptions) -> dict[str, object]:
    values = asdict(options)
    # Saved only while one is on, so a queue without them is as before.
    extension_options = sorted(values.pop("extension_options"))
    if extension_options:
        values["extension_options"] = extension_options
    # Likewise saved only while on (ADR 0050).
    if values.pop("json_words"):
        values["json_words"] = True
    return {key: str(value) if isinstance(value, Path) else value for key, value in values.items()}


def _with_required(found: "Extensions", kept: set[str]) -> set[str]:
    """``kept`` without the options whose required option is not kept."""
    while gone := {
        key
        for key in kept
        if (option := found.option(key)) is not None
        and option.requires is not None
        and option.requires not in kept
    }:
        kept = kept - gone
    return kept


def _extension_options(raw: object) -> frozenset[str]:
    """Options installed and supported on this computer now, whose required
    option is kept and that no kept option excludes, with the choices of those
    options that no kept option excludes, as ``key=value``; others are dropped."""
    from dusty import extensions

    if not isinstance(raw, list) or not all(isinstance(key, str) for key in raw):
        raise ValueError("Invalid extension options")
    found = extensions.active()
    kept = {key for key in raw if (option := found.option(key)) is not None and option.supported()}
    kept = _with_required(found, kept)
    # What a kept option excludes goes, then the options that required it.
    excluded = found.excluded(kept)
    kept = _with_required(found, kept - excluded)
    choices = {
        entry
        for entry in raw
        if (option := found.choice_of(entry)) is not None
        and option.key in kept
        and entry.partition("=")[0] not in excluded
    }
    return frozenset(kept | choices)


def _language(value: object) -> str | None:
    from dusty.core.languages import LANGUAGE_CODES

    return value if isinstance(value, str) and value in LANGUAGE_CODES else None


def save_batch(path: Path, options: BatchOptions, jobs: list[Job]) -> None:
    atomic_json(
        path,
        {
            "schema_version": 1,
            "options": _options_dict(options),
            "jobs": [
                {
                    "id": str(job.id),
                    "source": str(job.source),
                    "relative_dir": str(job.relative_dir) if job.relative_dir else None,
                    "status": job.status.value,
                    "failure": job.failure.value if job.failure else None,
                    "progress": job.progress,
                    "outputs": [str(output) for output in job.outputs],
                    "backend_used": job.backend_used,
                    "gpu_fallback": job.gpu_fallback,
                    "duration_sec": job.duration_sec,
                    "elapsed_sec": job.elapsed_sec,
                    # Only a file transcribed again in a chosen language has one, so a queue
                    # without such a file is saved exactly as before (ADR 0049).
                    **({"language": job.language} if job.language else {}),
                }
                for job in jobs
            ],
        },
    )


def load_batch(path: Path) -> tuple[BatchOptions, list[Job]] | None:
    data = _read(path)
    if data is None:
        return None
    try:
        if data["schema_version"] != 1:
            raise ValueError("Unknown queue schema")
        raw = data["options"]
        options = BatchOptions(
            model_id=raw["model_id"],
            output_dir=Path(raw["output_dir"]) if raw["output_dir"] is not None else None,
            formats=tuple(raw["formats"]),
            language=raw["language"],
            task=raw["task"],
            backend=raw["backend"],
            threads=raw["threads"],
            vad=raw["vad"],
            prompt=raw["prompt"],
            collision=raw["collision"],
            same_folder=raw["same_folder"],
            keep_structure=raw["keep_structure"],
            # Queues saved before 1.2 have no transcript extras: they stay off.
            time_markers=raw.get("time_markers", False),
            marker_minutes=raw.get("marker_minutes", MARKER_MINUTES_DEFAULT),
            mark_unsure=raw.get("mark_unsure", False),
            unsure_level=raw.get("unsure_level", "very"),
            extension_options=_extension_options(raw.get("extension_options", [])),
            # Saved only while on, as the extension options are.
            json_words=raw.get("json_words", False),
        )
        jobs = []
        for item in data["jobs"]:
            relative = Path(item["relative_dir"]) if item["relative_dir"] else None
            if relative and (relative.root or relative.drive or ".." in relative.parts):
                raise ValueError("Invalid relative output directory")
            job = Job(
                source=Path(item["source"]),
                id=UUID(item["id"]),
                relative_dir=relative,
                status=JobStatus(item["status"]),
                failure=FailureCode(item["failure"]) if item["failure"] else None,
                progress=float(item["progress"]),
                outputs=[Path(value) for value in item["outputs"]],
                backend_used=item["backend_used"],
                gpu_fallback=bool(item["gpu_fallback"]),
                duration_sec=float(item.get("duration_sec", 0.0)),
                elapsed_sec=float(item.get("elapsed_sec", 0.0)),
                # Queues saved before the language probe have none; an unknown code
                # is dropped, so the file runs in the batch's language.
                language=_language(item.get("language")),
            )
            if job.status not in {JobStatus.DONE, JobStatus.SKIPPED} or (
                job.status == JobStatus.DONE
                and (not job.outputs or not all(output.is_file() for output in job.outputs))
            ):
                job.status = JobStatus.QUEUED
                job.failure = None
                job.progress = 0.0
                job.elapsed_sec = 0.0
                job.outputs = []
            jobs.append(job)
        return options, jobs
    except (KeyError, TypeError, ValueError):
        suffix = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        path.rename(path.with_name(path.name + ".corrupt-" + suffix))
        return None


def clear_history(path: Path) -> None:
    from dusty.work_area import linked

    if linked(path):
        return
    path.unlink(missing_ok=True)


def load_settings(path: Path) -> dict[str, Any]:
    """Return defaults after quarantining malformed or unknown settings."""
    data = _read(path)
    if data is None:
        return _MissingSettings(schema_version=1)
    try:
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("Unknown settings schema")
        _validate_settings(data)
        return data
    except (ValueError, TypeError):
        pass
    suffix = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    path.rename(path.with_name(path.name + ".corrupt-" + suffix))
    return _MissingSettings(schema_version=1)


def save_settings(path: Path, settings: dict[str, Any]) -> None:
    if settings.get("schema_version") != 1:
        raise ValueError("Unknown settings schema")
    _validate_settings(settings)
    if not isinstance(settings, _MissingSettings):
        atomic_json(path, settings)
        return
    # Re-read even after a missing-default result. If it is still absent, first
    # publication is atomic and exclusive: a concurrent writer cannot be lost.
    latest = load_settings(path)
    latest.update(settings)
    _validate_settings(latest)
    if not isinstance(latest, _MissingSettings):
        atomic_json(path, latest)
        return
    try:
        _atomic_json(path, latest, overwrite=False)
    except _StateAppeared:
        latest = load_settings(path)
        if isinstance(latest, _MissingSettings):
            raise StateSaveError("Local state changed during first publication") from None
        latest.update(settings)
        _validate_settings(latest)
        atomic_json(path, latest)
    except OSError as error:
        raise StateSaveError("Local application state could not be saved") from error


def _validate_settings(settings: dict[str, Any]) -> None:
    """Validate persisted batch preferences; leave UI and probe fields intact."""
    names = {field.name for field in fields(BatchOptions)}
    preferences: dict[str, Any] = {"model_id": "tiny", "output_dir": Path(".")}
    preferences.update({key: value for key, value in settings.items() if key in names})
    if preferences["model_id"] is None:
        # A cleared GUI choice is valid storage, but never a runnable batch.
        preferences["model_id"] = "tiny"
    if "output_dir" in settings:
        if not isinstance(settings["output_dir"], str) or not settings["output_dir"]:
            raise ValueError("Invalid saved output directory")
        preferences["output_dir"] = Path(settings["output_dir"])
    if "formats" in settings:
        if not isinstance(settings["formats"], list):
            raise ValueError("Invalid saved formats")
        preferences["formats"] = tuple(settings["formats"])
    if "extension_options" in settings:
        options = settings["extension_options"]
        if not isinstance(options, list) or not all(isinstance(key, str) for key in options):
            raise ValueError("Invalid saved extension options")
        preferences["extension_options"] = frozenset(options)
    BatchOptions(**preferences)

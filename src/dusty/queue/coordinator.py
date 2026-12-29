"""Run one offline file at a time through the shared headless pipeline."""

import errno
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from dusty import extensions
from dusty.core import BatchOptions, FailureCode, Job, JobStatus, Transcript
from dusty.core.types import Cancellation, CollisionPolicy, EngineBackend
from dusty.engine.binaries import ffmpeg_path, ffprobe_path, gpu_backend, whisper_path
from dusty.models import Model, ModelCorrupt, ModelMissing, ModelRegistry, can_translate
from dusty.platform.power import prevent_sleep
from dusty.runtime_paths import RuntimePaths
from dusty.work_area import OwnedWork, cleanup_owned, linked, managed_destination, protected_paths

from .outputs import OutputExistsError, output_targets, write_outputs
from .storage import StateSaveError, save_batch

_LOG = logging.getLogger("dusty")


@dataclass(frozen=True)
class _CancellationGroup:
    events: tuple[Cancellation, ...]

    def is_set(self) -> bool:
        return any(event.is_set() for event in self.events)


class UnsupportedOptions(ValueError):
    """The selected model cannot honor these batch options; nothing was started."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


ENGLISH_ONLY_LANGUAGES = frozenset({"auto", "en"})


def check_model_options(model: Model, options: BatchOptions) -> None:
    """Refuse task and language choices the selected model cannot honor."""
    if options.task == "translate" and not can_translate(model):
        raise UnsupportedOptions("Selected model cannot translate", "TRANSLATE_UNSUPPORTED")
    if options.language not in ENGLISH_ONLY_LANGUAGES and model.english_only:
        raise UnsupportedOptions("Selected model is English-only", "LANGUAGE_UNSUPPORTED")


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    """Device, file ID (inode on macOS, file index on Windows), size and mtime."""
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _source_lost(source: Path, identity: tuple[int, int, int, int]) -> FailureCode | None:
    """After decoding, refuse a recording that vanished or changed (D-MAC-023)."""
    try:
        current = source.stat()
    except FileNotFoundError:
        return FailureCode.NOT_FOUND
    except OSError:
        return FailureCode.UNREADABLE
    return None if _identity(current) == identity else FailureCode.UNREADABLE


def cleanup_orphaned_work(work_root: Path) -> None:
    """Preserve legacy/unrecognized work; remove only a matching owned inventory."""
    if linked(work_root) or not work_root.is_dir():
        return
    protected = protected_paths(work_root.parent)
    for candidate in work_root.iterdir():
        if candidate.is_dir():
            cleanup_owned(candidate, protected=protected, work_root=work_root)


def failure_code(exc: BaseException) -> str:
    """The fixed code the log gives a failed engine: its StageFailed reason, else
    out_of_memory, os_error or unexpected; never an exception's name or text."""
    if isinstance(exc, extensions.StageFailed):
        return exc.reason
    if isinstance(exc, MemoryError):
        return "out_of_memory"
    if isinstance(exc, OSError):
        return "os_error"
    return "unexpected"


def engine_prompt(options: BatchOptions) -> tuple[str, bool]:
    """The engine prompt, and whether to carry it through the whole recording.

    Without extensions, with their options off, or when the user gave hints of
    their own, it is the user's prompt exactly as before, never carried. Only
    without the user's hints does an engine hint that is on give the engine
    its own prompt, carried when it asks for it. Carrying the user's hints
    too can start repetition loops (measured in the add-on's trial), and
    the user's hints are never changed. A hint applies only to its languages
    and only while its option is supported. Neither text is ever logged.
    """
    found = extensions.active()
    hints = [
        hint
        for hint in found.engine_hints
        if hint.option in options.extension_options
        and options.language in hint.languages
        and (option := found.option(hint.option)) is not None
        and option.supported()
    ]
    if not hints:
        return options.prompt, False
    if options.prompt.strip():
        return options.prompt, False
    return " ".join(hint.prompt for hint in hints), any(hint.carry for hint in hints)


class Coordinator:
    """Process a persisted batch, with per-file GPU fallback and cleanup."""

    def __init__(self, paths: RuntimePaths, registry: ModelRegistry):
        self.paths = paths
        self.registry = registry
        self.state_path = paths.user_dir / "state/queue.json"
        self.work_root = paths.user_dir / "work"

    def _stages(
        self, job: Job, options: BatchOptions
    ) -> list[tuple[extensions.Stage, Path | None]]:
        """The extension stages whose options are on, each with its verified model.

        An option this computer does not support never runs, even from a
        restored queue. A model removed or damaged after Start costs only what
        that stage adds, like a stage failure, never the transcript.
        """
        found = extensions.active()
        chosen: list[tuple[extensions.Stage, Path | None]] = []
        for stage in found.stages:
            option = found.option(stage.option)
            if stage.option not in options.extension_options or option is None:
                continue
            if option.requires is not None and option.requires not in options.extension_options:
                continue
            if option.key in found.excluded(options.extension_options):
                continue
            if not option.supported():
                _LOG.warning(
                    "job_id=%s stage_skipped stage=%s reason=unsupported", job.id, stage.option
                )
                continue
            model: Path | None = None
            if option.model is not None:
                try:
                    model = self.registry.extra_path(option.model)
                except (ModelMissing, ModelCorrupt) as exc:
                    job.stage_failed = stage.failed
                    reason = "model_missing" if isinstance(exc, ModelMissing) else "model_corrupt"
                    _LOG.warning(
                        "job_id=%s stage_failed stage=%s reason=%s", job.id, stage.option, reason
                    )
                    continue
            chosen.append((stage, model))
        return chosen

    def _engine(
        self, job: Job, options: BatchOptions
    ) -> tuple[extensions.Engine, Path, Path] | None:
        """The extension engine whose option is on, with its verified model and the
        verified voice detection model; None when Whisper transcribes the job.

        Never for a translation. An option this computer does not support never
        runs, even from a restored queue. A model removed or damaged after Start
        costs only the engine: Whisper transcribes the job and the list says so.
        """
        if options.task != "transcribe":
            return None
        found = extensions.active()
        for engine in found.engines:
            option = found.option(engine.option)
            if engine.option not in options.extension_options or option is None:
                continue
            if option.requires is not None and option.requires not in options.extension_options:
                continue
            if option.key in found.excluded(options.extension_options):
                continue
            if option.model is None or not option.supported():
                _LOG.warning(
                    "job_id=%s engine_skipped engine=%s reason=unsupported", job.id, engine.option
                )
                continue
            try:
                return engine, self.registry.extra_path(option.model), self.registry.vad_path()
            except (ModelMissing, ModelCorrupt) as exc:
                job.stage_failed = engine.failed
                reason = "model_missing" if isinstance(exc, ModelMissing) else "model_corrupt"
                _LOG.warning(
                    "job_id=%s engine_failed engine=%s reason=%s", job.id, engine.option, reason
                )
                return None
        return None

    def _engine_transcript(
        self,
        job: Job,
        chosen: tuple[extensions.Engine, Path, Path],
        wav: Path,
        work: Path,
        owned: OwnedWork,
        backend: EngineBackend,
        threads: int,
        duration_sec: float,
        cancel: Cancellation | None,
        progress: Callable[[float], None],
    ) -> Transcript | None:
        """The engine's transcript, or None when it failed and Whisper is to run.

        A cancel marks the job cancelled. Any failure, StageFailed or another
        exception, shows the engine's text in the list; the log names only
        StageFailed's fixed reason or the exception's type, never its text, so a
        job is never lost to an engine. The transcript's backend is where the engine
        ran; a graphics card job it finished on the processor is marked so, as a
        Whisper GPU fallback is.
        """
        engine, model, vad_model = chosen
        started = time.monotonic()
        try:
            transcript = engine.run(
                extensions.EngineInput(
                    job.id,
                    wav,
                    work,
                    owned.record,
                    model,
                    vad_model,
                    backend != "cpu",
                    threads,
                    duration_sec,
                    cancel,
                    progress,
                )
            )
        except Exception as exc:  # noqa: BLE001 - Whisper takes over; only a fixed code is logged
            failed = exc if isinstance(exc, extensions.StageFailed) else None
            if (failed is not None and failed.cancelled) or (
                cancel is not None and cancel.is_set()
            ):
                job.status = JobStatus.CANCELLED
                return None
            job.stage_failed = engine.failed
            code = failed.exit_code if failed is not None else None
            if code is None:
                _LOG.warning(
                    "job_id=%s engine_failed engine=%s reason=%s",
                    job.id,
                    engine.option,
                    failure_code(exc),
                )
            else:
                _LOG.warning(
                    "job_id=%s engine_failed engine=%s reason=%s exit_code=%d",
                    job.id,
                    engine.option,
                    failure_code(exc),
                    code,
                )
            return None
        job.backend_used = transcript.backend
        job.gpu_fallback = backend != "cpu" and transcript.backend == "cpu"
        _LOG.info(
            "job_id=%s engine=%s backend=%s engine_sec=%.3f",
            job.id,
            engine.option,
            transcript.backend,
            time.monotonic() - started,
        )
        return transcript

    @prevent_sleep()
    def run_batch(
        self,
        jobs: list[Job],
        options: BatchOptions,
        *,
        cancel: threading.Event | None = None,
        cancel_current: threading.Event | None = None,
        on_change: Callable[[Job], None] | None = None,
        vulkan_ok: bool | None = None,
        on_collision: Callable[[Job], CollisionPolicy] | None = None,
    ) -> list[Job]:
        """Save every transition; preserve finished jobs on restart."""
        check_model_options(self.registry.manifest.models[options.model_id], options)
        if options.threads < 1:
            raise ValueError("Threads must be positive")
        for job in jobs:
            if managed_destination(job.source, self.paths) or any(
                managed_destination(target, self.paths)
                for target in output_targets(job, replace(options, collision="overwrite"))
            ):
                raise ValueError("Managed folders cannot contain recordings or transcripts")
        self.work_root.mkdir(parents=True, exist_ok=True)
        save_batch(self.state_path, options, jobs)
        preexisting = {
            target.resolve()
            for entry in jobs
            for target in output_targets(entry, replace(options, collision="overwrite"))
            if target.exists()
        }
        produced: set[Path] = set()
        claimed = {
            target.resolve()
            for entry in jobs
            if entry.status in {JobStatus.DONE, JobStatus.SKIPPED}
            for target in output_targets(entry, replace(options, collision="overwrite"))
        }
        for job in jobs:
            if job.status in {JobStatus.DONE, JobStatus.SKIPPED}:
                continue
            if cancel and cancel.is_set():
                job.status = JobStatus.CANCELLED
                save_batch(self.state_path, options, jobs)
                continue

            job.elapsed_sec = 0.0

            signals = _CancellationGroup(
                tuple(event for event in (cancel, cancel_current) if event)
            )
            current_options = options
            nominal = output_targets(job, replace(options, collision="overwrite"))
            existing = [target for target in nominal if target.exists()]
            prior = [
                target
                for target in existing
                if target.resolve() in preexisting and target.resolve() not in produced
            ]
            repeated_name = any(target.resolve() in claimed for target in nominal)
            claimed.update(target.resolve() for target in nominal)
            skip_existing = False
            if repeated_name or (existing and not prior):
                current_options = replace(options, collision="keep_both")
            elif prior and options.collision == "ask" and on_collision:
                decision = on_collision(replace(job, outputs=prior))
                current_options = replace(options, collision=decision)
                skip_existing = decision == "skip"
            elif prior and options.collision in {"skip", "ask"}:
                skip_existing = True
            # A language chosen for this file alone, to run it again in; an
            # English-only model keeps English.
            if job.language and not self.registry.manifest.models[options.model_id].english_only:
                current_options = replace(current_options, language=job.language)
            # Skip, an Ask answered with Skip, or an Ask with nobody to answer is
            # decided before any probing, decoding or inference, so no native
            # process starts for a file that is skipped.
            if cancel and cancel.is_set():
                job.status = JobStatus.CANCELLED
                self._changed(job, options, jobs, on_change)
                continue
            try:
                job_started = time.monotonic()

                def changed(current: Job = job, started: float = job_started) -> None:
                    current.elapsed_sec = time.monotonic() - started
                    self._changed(current, options, jobs, on_change)

                job.failure = None
                job.progress = 0.0
                job.gpu_fallback = False
                job.stage_status = None
                job.stage_failed = None
                job.transcript = None
                job.written = {}
                job.detected_language = None
                if skip_existing:
                    job.failure = FailureCode.OUTPUT_EXISTS_SKIPPED
                    job.status = JobStatus.SKIPPED
                    changed()
                    continue
                self._run_one(job, current_options, signals, vulkan_ok, changed)
                if job.status == JobStatus.DONE:
                    produced.update(path.resolve() for path in job.outputs)
            except StateSaveError:
                job.failure = FailureCode.STATE_SAVE_FAILED
                job.status = JobStatus.FAILED
                if on_change:
                    on_change(job)
                break  # Do not run more files without a durable recovery record.
            finally:
                if cancel_current:
                    cancel_current.clear()
        return jobs

    def _changed(
        self,
        job: Job,
        options: BatchOptions,
        jobs: list[Job],
        callback: Callable[[Job], None] | None,
    ) -> None:
        save_batch(self.state_path, options, jobs)
        _LOG.info("job_id=%s status=%s", job.id, job.status.value)
        if callback:
            callback(job)

    def _language(
        self,
        job: Job,
        options: BatchOptions,
        backend: EngineBackend,
        work: Path,
        owned: OwnedWork,
        cancel: Cancellation | None,
        changed: Callable[[], None],
    ) -> str:
        """The language for the run: the chosen one, or what the probe finds at the first
        speech, or "auto" when the probe gives nothing (ADR 0049). Never fails the file."""
        from dusty.engine import language as probe

        if (
            not probe.should_probe(
                language=options.language,
                vad=options.vad,
                duration_sec=job.duration_sec,
            )
            or self.registry.manifest.models[options.model_id].english_only
        ):
            return options.language
        try:
            vad_model = self.registry.vad_path()
            model = self.registry.model_path(options.model_id)
        except (ModelMissing, ModelCorrupt, OSError):
            # Without the voice detection model, or one that cannot be read, the language
            # is found as before.
            return options.language
        if backend == "metal":
            from dusty.platform import virtual_mac

            # Metal never starts inside a virtual Mac (engine/whisper.py), so neither
            # does the probe there; the processor engine finds the language instead.
            if virtual_mac.is_virtual_mac():
                backend = "cpu"
        job.finding_language = True
        changed()
        try:
            piece = work / "probe.wav"
            written = probe.write_piece(work / "audio.wav", piece)
            # Recorded once written, so the work area's cleanup removes it.
            owned.record("probe.wav")
            if not written:
                return options.language
            found = probe.probe_language(
                whisper_path(self.paths.bin_dir, backend),
                model,
                vad_model,
                piece,
                threads=options.threads,
                backend=backend,
                cancel=cancel,
            )
        except OSError:
            found = None
        finally:
            job.finding_language = False
            changed()
        return found or options.language

    def _run_one(
        self,
        job: Job,
        options: BatchOptions,
        cancel: Cancellation | None,
        vulkan_ok: bool | None,
        changed: Callable[[], None],
    ) -> None:
        from dusty.engine import (
            DecoderError,
            EngineError,
            probe_audio,
            run_whisper,
            transcode_audio,
        )

        owned = OwnedWork(self.work_root, "job")
        work = owned.path
        identity: tuple[int, int, int, int] | None = None
        try:
            job.status = JobStatus.PREFLIGHT
            changed()
            if not job.source.is_file():
                job.failure = FailureCode.NOT_FOUND
                return
            try:
                info = job.source.stat()
                size = info.st_size
                with job.source.open("rb"):
                    pass
            except OSError:
                job.failure = FailureCode.UNREADABLE
                return
            identity = _identity(info)
            if size == 0:
                job.failure = FailureCode.EMPTY_FILE
                return
            model = self.registry.model_path(options.model_id)
            vad = self.registry.vad_path() if options.vad else None
            stages = self._stages(job, options)
            probe = probe_audio(ffprobe_path(self.paths.bin_dir), job.source, cancel=cancel)
            if not probe.has_audio:
                job.failure = FailureCode.NO_AUDIO
                return
            job.duration_sec = probe.duration_sec
            estimated_wav = int(probe.duration_sec * 16000 * 2 + 4096)
            if shutil.disk_usage(work).free < estimated_wav * 2:
                job.failure = FailureCode.DISK_FULL
                return
            job.status = JobStatus.DECODING
            changed()
            wav = work / "audio.wav"
            decode_sec = transcode_audio(
                ffmpeg_path(self.paths.bin_dir), job.source, wav, cancel=cancel
            )
            owned.record("audio.wav")
            lost = _source_lost(job.source, identity)
            if lost:
                job.failure = lost
                return
            if probe.duration_sec == 0:
                probe = probe_audio(ffprobe_path(self.paths.bin_dir), wav, cancel=cancel)
                job.duration_sec = probe.duration_sec
            job.status = JobStatus.TRANSCRIBING
            changed()
            # vulkan_ok means the platform GPU probe passed. Any explicit GPU request
            # runs this platform's single GPU backend; backend_used records which.
            backend: EngineBackend = (
                "cpu"
                if options.backend == "cpu" or (options.backend == "auto" and not vulkan_ok)
                else gpu_backend()
            )
            executable = whisper_path(self.paths.bin_dir, backend)

            def progress(value: float) -> None:
                job.progress = value
                changed()

            transcript = None
            engine = self._engine(job, options)
            if engine is not None:
                transcript = self._engine_transcript(
                    job,
                    engine,
                    wav,
                    work,
                    owned,
                    backend,
                    options.threads,
                    probe.duration_sec,
                    cancel,
                    progress,
                )
                if job.status == JobStatus.CANCELLED:
                    return
                if transcript is None:
                    job.progress = 0.0
                    changed()
            if transcript is None:
                language = self._language(job, options, backend, work, owned, cancel, changed)
                prompt, carry = engine_prompt(options)
                try:
                    result = run_whisper(
                        executable,
                        model,
                        wav,
                        work / "raw",
                        model_id=options.model_id,
                        task=options.task,
                        language=language,
                        threads=options.threads,
                        duration_sec=probe.duration_sec,
                        backend=backend,
                        vad_model=vad,
                        prompt=prompt,
                        cancel=cancel,
                        on_progress=progress,
                        carry_prompt=carry,
                    )
                except EngineError as exc:
                    if backend == "cpu" or not exc.gpu_error or (cancel and cancel.is_set()):
                        raise
                    job.gpu_fallback = True
                    job.progress = 0.0
                    backend = "cpu"
                    # The processor run finds the language again for itself, whatever
                    # the graphics probe said (ADR 0049).
                    language = self._language(job, options, backend, work, owned, cancel, changed)
                    result = run_whisper(
                        whisper_path(self.paths.bin_dir, "cpu"),
                        model,
                        wav,
                        work / "raw",
                        model_id=options.model_id,
                        task=options.task,
                        language=language,
                        threads=options.threads,
                        duration_sec=probe.duration_sec,
                        backend="cpu",
                        vad_model=vad,
                        prompt=prompt,
                        cancel=cancel,
                        on_progress=progress,
                        carry_prompt=carry,
                    )
                job.backend_used = backend
                _LOG.info(
                    "job_id=%s model=%s backend=%s decode_sec=%.3f "
                    "process_sec=%.3f first_progress_sec=%.3f",
                    job.id,
                    options.model_id,
                    backend,
                    decode_sec,
                    result.process_sec,
                    result.first_progress_sec or 0.0,
                )
                for name, milliseconds in result.timings_ms.items():
                    _LOG.info("job_id=%s timing_%s_ms=%.3f", job.id, name, milliseconds)
                if result.bad_bytes:
                    # The engine wrote bytes that are not UTF-8; they were dropped
                    # and the rest of the transcript kept (ISSUE-067).
                    _LOG.info("job_id=%s engine_bad_bytes=%d", job.id, result.bad_bytes)
                transcript = result.transcript
            job.detected_language = transcript.language
            # SPEC 5.9 hook after parsing, before export: extension stages.
            # Text translation is still not implemented.
            for stage, stage_model in stages:
                job.status = JobStatus.PROCESSING
                job.stage_status = stage.status
                job.progress = 0.0
                changed()
                started = time.monotonic()
                try:
                    transcript = stage.run(
                        extensions.StageInput(
                            job.id,
                            wav,
                            transcript,
                            stage_model,
                            options.threads,
                            cancel,
                            progress,
                            options.extension_options,
                        )
                    )
                    _LOG.info(
                        "job_id=%s stage=%s stage_sec=%.3f",
                        job.id,
                        stage.option,
                        time.monotonic() - started,
                    )
                except extensions.StageFailed as exc:
                    if exc.cancelled:
                        job.status = JobStatus.CANCELLED
                        return
                    # The transcript is still written, without what the stage adds.
                    job.stage_failed = extensions.failed_text(stage, exc.reason)
                    if exc.exit_code is None:
                        _LOG.warning(
                            "job_id=%s stage_failed stage=%s reason=%s",
                            job.id,
                            stage.option,
                            exc.reason,
                        )
                    else:
                        _LOG.warning(
                            "job_id=%s stage_failed stage=%s reason=%s exit_code=%d",
                            job.id,
                            stage.option,
                            exc.reason,
                            exc.exit_code,
                        )
            job.stage_status = None
            job.status = JobStatus.EXPORTING
            changed()
            job.written = {}
            job.outputs = write_outputs(job, options, transcript, identities=job.written)
            # Kept in memory for extension actions only when a stage added something.
            annotated = bool(transcript.annotations) or any(
                segment.annotations for segment in transcript.segments
            )
            job.transcript = transcript if annotated else None
            job.progress = 1.0
            job.status = JobStatus.DONE
        except ModelMissing:
            job.failure = FailureCode.MODEL_MISSING
        except ModelCorrupt:
            job.failure = FailureCode.MODEL_CORRUPT
        except OutputExistsError:
            job.failure = FailureCode.OUTPUT_EXISTS_SKIPPED
            job.status = JobStatus.SKIPPED
        except DecoderError as exc:
            if cancel and cancel.is_set():
                job.status = JobStatus.CANCELLED
            elif exc.disk_full:
                job.failure = FailureCode.DISK_FULL
            elif exc.unreadable:
                lost = _source_lost(job.source, identity) if identity else None
                job.failure = lost or FailureCode.UNREADABLE
            else:
                job.failure = FailureCode.DECODE_ERROR
        except EngineError as exc:
            job.failure = FailureCode.GPU_ERROR if exc.gpu_error else FailureCode.ENGINE_ERROR
            if exc.cancelled:
                job.status = JobStatus.CANCELLED
                job.failure = None
        except StateSaveError:
            raise
        except OSError as exc:
            job.failure = (
                FailureCode.DISK_FULL
                if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112
                else FailureCode.OUTPUT_UNWRITABLE
            )
        except Exception:
            job.failure = FailureCode.INTERNAL_ERROR
        finally:
            if job.failure and job.status not in {JobStatus.SKIPPED, JobStatus.CANCELLED}:
                job.status = JobStatus.FAILED
            owned.record(
                "audio.wav",
                "raw.json",
                *(name for stage in extensions.active().stages for name in stage.work_files),
            )
            owned.cleanup(self.paths.user_dir)
            changed()

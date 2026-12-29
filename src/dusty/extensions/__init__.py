"""Extension points: what an extension may add to Dusty (docs/dev/extensions.md).

Dusty behaves exactly as it does without extensions while nothing is
registered: every point below is a list that is empty then. An extension is
the one package named EXTENSION_PACKAGE; when it is not installed, Dusty has
none. Its ``register(extensions)`` adds:

- ``options``: check boxes in Options, remembered while on, each with at
  most one list of values (a ``Choice``) under it, and usable only while
  the option it ``requires``, if any, is on, and not while an option that
  ``excludes`` it is on;
- ``stages``: steps after transcription and before the outputs are written;
- ``engines``: another engine that transcribes a job instead of Whisper
  while its option is on (Whisper runs whenever it cannot or fails);
- ``decorations``: labels for paragraphs and captions, and extra JSON fields;
- ``actions``: context menu entries for a finished file of this session;
- ``models``: extra downloadable model files, each with its own catalog file;
- ``helpers``: programs of the extension, started like the engine;
- ``engine_hints``: a prompt for the engine while an option is on;
- ``about``: lines About adds after the version, worked out when it opens;
- ``commands``: entries of the Help menu;
- ``texts``: every text it shows, so the user guide check knows its labels;
- ``data_files``: names of files it keeps at the top of Dusty's data folder,
  removed with Dusty's own data;
- ``log_lines`` and ``log_reasons``: the shapes of the lines it logs and the
  failure codes its stages and engines raise, which the log's privacy filter
  then keeps (``LogRules``, read once when the extension loads);
- ``name``: the name the window's title and heading show instead of Dusty;
  empty keeps Dusty.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from dusty.core import Segment, Transcript
from dusty.core.types import Cancellation

if TYPE_CHECKING:
    from dusty.core import BatchOptions, Job

# The one package that may register extensions.
EXTENSION_PACKAGE = "dusty_addons"


@dataclass(frozen=True)
class Choice:
    """A list of values under an option's check box, used while the box is on.

    ``values`` pairs each value with the text the list shows; the first is the
    default. Settings and saved queues hold any other value among the extension
    options as ``key=value``, so Dusty without the extension keeps it as it is.
    """

    key: str
    label: str
    help: str
    values: tuple[tuple[str, str], ...]
    # Added to the summary of choices for a value other than the default, with {value}.
    summary: str


def held(choice: Choice, value: str) -> str | None:
    """How the extension options hold ``value``: None for the default."""
    return None if value == choice.values[0][0] else f"{choice.key}={value}"


def chosen(choice: Choice, options: Iterable[str]) -> str:
    """The value ``options`` hold for ``choice``; the default when none or an unknown one."""
    known = {value for value, _text in choice.values}
    for entry in options:
        key, sep, value = entry.partition("=")
        if sep and key == choice.key and value in known:
            return value
    return choice.values[0][0]


@dataclass(frozen=True)
class Option:
    """A check box in Options. Settings and saved queues hold it only while on."""

    key: str
    row: str
    label: str
    help: str
    # Added to the summary of choices while on.
    summary: str
    # Shown, with the box disabled, when ``supported()`` is False; a callable is
    # asked again each time Options refreshes.
    unsupported: str | Callable[[], str]
    supported: Callable[[], bool]
    # The extra model it needs, its start hint while missing, and the button text.
    model: str | None = None
    model_missing: str = ""
    download: str = ""
    # A list under the box, enabled while the box is on.
    choice: Choice | None = None
    # Another option's key: this box is usable, and on, only while that option is on.
    requires: str | None = None
    # Keys of other options, or of their lists, not used while this option is on:
    # a named option's box and list, or a named list alone, are disabled and the
    # batch holds none of them; settings keep them as the user left them. Whether
    # this option is on is read without following exclusions. Never itself, the
    # option it requires, or an option that excludes it (refuse_stuck_exclusions).
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageInput:
    job_id: UUID
    # The job's decoded 16 kHz WAV, in its owned work folder.
    wav: Path
    transcript: Transcript
    # The verified extra model, when the stage's option needs one.
    model: Path | None
    threads: int
    cancel: Cancellation | None
    on_progress: Callable[[float], None]
    # The batch's extension options, with its choices as ``key=value``.
    extension_options: frozenset[str] = frozenset()


class StageFailed(Exception):
    """A stage failed or was cancelled. Carries only a fixed reason, never text or paths.

    The reason is a code the extension lists in ``log_reasons`` (or one of the
    log's own codes), and ``exit_code`` a helper program's exit code, if any.
    """

    def __init__(self, reason: str, *, cancelled: bool = False, exit_code: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.cancelled = cancelled
        self.exit_code = exit_code


@dataclass(frozen=True)
class Stage:
    """Runs after transcription, before the outputs are written, while its option is on.

    If it fails, the file is still saved without what it adds, and the list
    shows ``failed`` for it. ``work_files`` are names it may leave in the job's
    owned work folder; they are removed with the job's other work files.

    ``messages`` pairs a StageFailed reason with a fixed text the list shows
    instead of ``failed`` when the stage fails for that reason. The text is
    shown exactly as registered; any other reason shows ``failed``.
    """

    option: str
    status: str
    failed: str
    run: Callable[[StageInput], Transcript]
    work_files: tuple[str, ...] = ()
    messages: tuple[tuple[str, str], ...] = ()


def failed_text(stage: Stage, reason: str) -> str:
    """The text the list shows when ``stage`` fails for ``reason``."""
    return next((text for key, text in stage.messages if key == reason), stage.failed)


@dataclass(frozen=True)
class EngineInput:
    job_id: UUID
    # The job's decoded 16 kHz WAV, in its owned work folder.
    wav: Path
    # The job's owned work folder. A file the engine writes there must be a plain
    # name (no folders) passed to ``record`` once written; it is removed with the
    # job's other work files.
    work: Path
    record: Callable[[str], None]
    # The verified extra model of the engine's option, and the verified voice
    # detection model.
    model: Path
    vad_model: Path
    # False when the job runs on the processor.
    gpu: bool
    threads: int
    duration_sec: float
    cancel: Cancellation | None
    on_progress: Callable[[float], None]


@dataclass(frozen=True)
class Engine:
    """Transcribes a job instead of Whisper while its option is on.

    The option names the model (``Option.model``). The engine is used only to
    transcribe, never to translate, and gets no prompt. With ``english_only`` the
    recording is treated as English and Options shows the language as English.
    If its model or the voice detection model is missing or damaged, or it
    raises StageFailed (not cancelled) or any other exception, Whisper
    transcribes the job as without it and the list shows ``failed``. A
    StageFailed marked cancelled, or a cancel, cancels the job. The returned
    transcript's ``backend`` says where it ran.
    """

    option: str
    english_only: bool
    failed: str
    run: Callable[[EngineInput], Transcript]


class Decoration(Protocol):
    """Labels for paragraphs and captions, and extra JSON fields.

    Used only for a transcript it ``applies`` to. A paragraph of TXT or DOCX
    starts where the label changes, with the label in bold; SRT cues start with
    "label: " and VTT cues carry it as their voice.
    """

    def applies(self, transcript: Transcript) -> bool: ...

    def label(self, transcript: Transcript, segment: Segment) -> str | None: ...

    def json_segment(self, transcript: Transcript, segment: Segment) -> dict[str, Any]: ...

    def json_transcript(self, transcript: Transcript) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Action:
    """A context menu entry for one finished file of this session.

    ``run`` gets the main window, the job and the options it was written
    with. A ``default`` action also runs when the file is double clicked.
    """

    label: str
    available: Callable[[Job], bool]
    run: Callable[[Any, Job, BatchOptions], None]
    default: bool = False


@dataclass(frozen=True)
class ExtraModel:
    """A downloadable model file with its own catalog file in the resources folder.

    The catalog file has the downloader's format: schema_version 1 and a
    ``models`` list holding this one entry.
    """

    id: str
    catalog: str
    name: str
    quality: str
    note: str
    best_for: str


@dataclass(frozen=True)
class Helper:
    """A program frozen next to dusty-fetch; in a source tree, ``python -m module``."""

    name: str
    module: str


@dataclass(frozen=True)
class EngineHint:
    """A prompt the engine gets while ``option`` is on, for these languages only.

    It is used only when the user gave no hints of their own: with hints,
    the engine gets exactly the user's prompt, as without extensions.
    ``carry`` keeps it steering through the whole recording instead of only
    the first window.
    """

    option: str
    languages: frozenset[str]
    prompt: str
    carry: bool = False


@dataclass(frozen=True)
class Command:
    """A Help menu entry; ``run`` gets the main window."""

    label: str
    run: Callable[[Any], None]


# The kinds of number a logged value may be (``LogValue.number``).
LOG_INTEGER = "integer"
LOG_DECIMAL = "decimal"


@dataclass(frozen=True)
class LogValue:
    """What one logged value may be: a number of ``number``'s kind, one of ``codes``, or
    either (for example a count or "auto")."""

    number: str = ""
    codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class LogLine:
    """A line an extension logs: ``job_id=<the job's id>``, then each field as
    ``key=value`` in this order, separated by single spaces. Nothing else may follow."""

    fields: tuple[tuple[str, LogValue], ...]


@dataclass(frozen=True)
class LogRules:
    """What the log's privacy filter keeps from an extension, read once when it loads.

    Later changes to the registrations are not seen. ``stages`` and ``engines``
    are the option keys of its stages and engines, ``reasons`` its failure codes.
    """

    stages: tuple[str, ...] = ()
    engines: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    lines: tuple[LogLine, ...] = ()


def log_rules_of(extensions: Extensions) -> LogRules:
    """A frozen copy of what ``extensions`` registered for the log."""
    return LogRules(
        stages=tuple(str(stage.option) for stage in extensions.stages),
        engines=tuple(str(engine.option) for engine in extensions.engines),
        reasons=tuple(str(code) for code in extensions.log_reasons),
        lines=tuple(line for line in extensions.log_lines if isinstance(line, LogLine)),
    )


def reason(option: Option) -> str:
    """The text Options shows while ``option`` is not supported."""
    return option.unsupported() if callable(option.unsupported) else option.unsupported


@dataclass
class Extensions:
    options: list[Option] = field(default_factory=list)
    stages: list[Stage] = field(default_factory=list)
    engines: list[Engine] = field(default_factory=list)
    decorations: list[Decoration] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    models: list[ExtraModel] = field(default_factory=list)
    helpers: list[Helper] = field(default_factory=list)
    engine_hints: list[EngineHint] = field(default_factory=list)
    about: list[Callable[[], str | None]] = field(default_factory=list)
    commands: list[Command] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    # The window's title and heading; empty keeps Dusty's own name.
    name: str = ""
    # Plain file names in the data folder itself, never paths; see installer_cleanup.
    data_files: list[str] = field(default_factory=list)
    # The lines it logs and its failure codes; see LogRules and dusty.privacy.logging.
    log_lines: list[LogLine] = field(default_factory=list)
    log_reasons: list[str] = field(default_factory=list)

    def option(self, key: str) -> Option | None:
        return next((option for option in self.options if option.key == key), None)

    def choice_of(self, entry: str) -> Option | None:
        """The option whose choice ``entry`` holds a known value of, as ``key=value``."""
        key, sep, value = entry.partition("=")
        for option in self.options:
            choice = option.choice
            if sep and choice is not None and choice.key == key:
                return option if any(value == known for known, _ in choice.values) else None
        return None

    def excluded(self, held: Iterable[str]) -> frozenset[str]:
        """The option and list keys that the options in ``held`` exclude."""
        keys = set(held)
        return frozenset(
            key for option in self.options if option.key in keys for key in option.excludes
        )

    def model(self, model_id: str) -> ExtraModel | None:
        return next((model for model in self.models if model.id == model_id), None)

    def decorations_for(self, transcript: Transcript) -> list[Decoration]:
        return [item for item in self.decorations if item.applies(transcript)]


def _package() -> ModuleType | None:
    """The extension package, or None when it is not installed.

    A static import, so the offline checks see exactly what is imported. Any
    other missing module is an error of the installed extension and is raised.
    """
    try:
        # Absent from public Dusty, which mypy checks too.
        import dusty_addons as package  # type: ignore[import-not-found, unused-ignore]
    except ModuleNotFoundError as error:
        if error.name != EXTENSION_PACKAGE:
            raise
        return None
    return package


# The log rules of the loaded extension, frozen once by ``loaded``.
_loaded_rules: list[LogRules] = []


@cache
def loaded() -> Extensions:
    """The installed extension's registrations; empty when it is not installed.

    Its log rules are frozen here, once: what it registers later is not logged.
    """
    extensions = Extensions()
    package = _package()
    if package is not None:
        package.register(extensions)
        refuse_stuck_exclusions(extensions)
    _loaded_rules[:] = [log_rules_of(extensions)]
    return extensions


def refuse_stuck_exclusions(found: Extensions) -> None:
    """An option may not exclude itself, the option it requires, or an option that
    excludes it: each would leave a box disabled while checked, so that the user could
    turn neither off. A ValueError, like any other error of an installed extension."""
    for option in found.options:
        for key in option.excludes:
            other = found.option(key)
            if key in (option.key, option.requires) or (
                other is not None and option.key in other.excludes
            ):
                raise ValueError("Extension options exclude each other")


_chosen: list[tuple[Extensions, LogRules]] = []


def active() -> Extensions:
    """The extensions Dusty uses: those loaded, unless a test chose others."""
    return _chosen[-1][0] if _chosen else loaded()


def log_rules() -> LogRules:
    """The frozen log rules of the extensions Dusty uses. None are loaded for it: before
    the extension has loaded, the log keeps only Dusty's own lines."""
    if _chosen:
        return _chosen[-1][1]
    return _loaded_rules[0] if _loaded_rules else LogRules()


@contextmanager
def use(extensions: Extensions) -> Iterator[Extensions]:
    """Use these extensions instead, for tests; ``Extensions()`` is Dusty without any.
    Their log rules are frozen as they are now, as when an extension loads."""
    refuse_stuck_exclusions(extensions)
    _chosen.append((extensions, log_rules_of(extensions)))
    try:
        yield extensions
    finally:
        _chosen.pop()


class TextTranslator(Protocol):
    """Future local language-to-language translation after parsing (V2, not used)."""

    def available_pairs(self) -> list[tuple[str, str]]: ...

    def translate(self, transcript: Transcript, target_lang: str) -> Transcript: ...

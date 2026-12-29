"""The extension points (docs/dev/extensions.md) with a made up extension.

"Notes" labels every segment "Part 1" or "Part 2" and needs a model file. It
exercises each point the way a real extension would, without any real one.
"""

import hashlib
import json
import re
import shutil
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_coordinator_collisions import native, paths  # noqa: F401

from dusty import extensions
from dusty.core import BatchOptions, Job, JobStatus, Segment, Transcript, Word
from dusty.core.types import annotate, annotation
from dusty.models import ModelCorrupt, ModelMissing, ModelRegistry, load_manifest
from dusty.queue import Coordinator
from dusty.queue.storage import load_batch, save_batch
from dusty.runtime_paths import RuntimePaths

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = load_manifest(ROOT / "resources/models.json")
NOTES = "notes"
MODEL = "notes-model"
CONTENT = b"notes model bytes"


class Parts:
    def applies(self, transcript: Transcript) -> bool:
        return annotation(transcript, "parts", False)

    def label(self, transcript: Transcript, segment: Segment) -> str | None:
        part = annotation(segment, "part")
        return None if part is None else f"Part {part}"

    def json_segment(self, transcript: Transcript, segment: Segment) -> dict[str, Any]:
        return {"part": annotation(segment, "part")}

    def json_transcript(self, transcript: Transcript) -> dict[str, Any]:
        return {"parts": 2}


def extension_catalog(entry: dict) -> dict:
    return {"schema_version": 1, "kind": "extension", "models": [entry]}


class Behaviour:
    def __init__(self) -> None:
        self.mode = "label"
        self.reason = "notes exit 5"
        self.seen: list[extensions.StageInput] = []


def notes(behaviour: Behaviour, *, supported: bool = True) -> extensions.Extensions:
    """The made up extension; ``supported`` is read on each call, like a real gate."""

    def run(given: extensions.StageInput) -> Transcript:
        behaviour.seen.append(given)
        given.on_progress(0.5)
        (given.wav.parent / "notes.tmp").write_text("times only", encoding="utf-8")
        if behaviour.mode == "fail":
            raise extensions.StageFailed(behaviour.reason)
        if behaviour.mode == "cancel":
            raise extensions.StageFailed("cancelled", cancelled=True)
        if behaviour.mode == "nothing":
            return replace(given.transcript)
        segments = tuple(
            annotate(segment, "part", 1 if index == 0 else 2)
            for index, segment in enumerate(given.transcript.segments)
        )
        return annotate(replace(given.transcript, segments=segments), "parts", True)

    found = extensions.Extensions()
    found.options.append(
        extensions.Option(
            key=NOTES,
            row="Notes",
            label="Add notes",
            help="Labels each part.",
            summary="notes added",
            unsupported="Not on this computer.",
            supported=lambda: supported,
            model=MODEL,
            model_missing="Download notes first.",
            download="Download notes",
        )
    )
    found.stages.append(
        extensions.Stage(NOTES, "Adding notes", "Done, without notes", run, ("notes.tmp",))
    )
    found.decorations.append(Parts())
    found.models.append(
        extensions.ExtraModel(MODEL, "notes-models.json", "Notes", "For notes", "Small", "Notes")
    )
    found.helpers.append(extensions.Helper("dusty-notes", "dusty_notes"))
    return found


class Registry:
    def __init__(self, folder: Path, model: str = "installed"):
        self.folder, self.manifest, self.model = folder, MANIFEST, model

    def model_path(self, model_id: str) -> Path:
        return self.folder / MANIFEST.models[model_id].file_name

    def vad_path(self) -> Path:
        return self.folder / MANIFEST.vad_file_name

    def extra_path(self, model_id: str) -> Path:
        assert model_id == MODEL
        if self.model == "missing":
            raise ModelMissing("missing")
        if self.model == "corrupt":
            raise ModelCorrupt("corrupt")
        return self.folder / "dusty-notes.onnx"


def run(
    tmp_path,
    paths,  # noqa: F811
    behaviour,
    *,
    on=True,
    model="installed",
    out="out",
    found=None,
    held=(),
):
    source = tmp_path / "in" / "talk.wav"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"RIFF public fixture stand-in")
    options = BatchOptions(
        "tiny",
        tmp_path / out,
        formats=("txt", "srt", "vtt", "json", "docx"),
        backend="cpu",
        extension_options=(frozenset({NOTES}) if on else frozenset()) | frozenset(held),
    )
    job = Job(source)
    with extensions.use(found or notes(behaviour)):
        Coordinator(paths, Registry(tmp_path / "models", model)).run_batch(
            [job], options, cancel=threading.Event()
        )
    return job


def outputs(job: Job) -> dict[str, bytes]:
    return {path.suffix[1:]: path.read_bytes() for path in job.outputs}


def test_without_the_extension_package_there_are_no_extensions(monkeypatch) -> None:
    # None in sys.modules makes the import fail exactly as a package not installed.
    monkeypatch.setitem(sys.modules, extensions.EXTENSION_PACKAGE, None)
    extensions.loaded.cache_clear()
    try:
        assert extensions.loaded() == extensions.Extensions()
    finally:
        extensions.loaded.cache_clear()


class _BrokenDependency:
    """Importing the extension package fails on a module it needs."""

    def find_spec(self, name, path=None, target=None):
        if name == extensions.EXTENSION_PACKAGE:
            raise ModuleNotFoundError("No module named 'dusty_missing'", name="dusty_missing")
        return None


def test_an_extension_that_fails_to_import_is_an_error(monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, extensions.EXTENSION_PACKAGE, raising=False)
    monkeypatch.setattr(sys, "meta_path", [_BrokenDependency(), *sys.meta_path])
    extensions.loaded.cache_clear()
    try:
        with pytest.raises(ModuleNotFoundError) as error:
            extensions.loaded()
        assert error.value.name == "dusty_missing"
    finally:
        extensions.loaded.cache_clear()


def test_use_chooses_extensions_until_it_ends() -> None:
    outer, inner = extensions.Extensions(), notes(Behaviour())
    with extensions.use(outer):
        assert extensions.active() is outer
        with extensions.use(inner):
            assert extensions.active() is inner
        assert extensions.active() is outer
    assert extensions.active() is extensions.loaded()


def test_a_stage_runs_after_transcription_and_decorates_every_format(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    behaviour = Behaviour()
    job = run(tmp_path, paths, behaviour)
    assert job.status == JobStatus.DONE and job.stage_failed is None
    given = behaviour.seen[0]
    assert given.model == tmp_path / "models/dusty-notes.onnx"
    assert given.threads >= 1 and given.wav.name == "audio.wav"
    out = outputs(job)
    assert out["txt"].decode().startswith("Part 1: ")
    assert "Part 1: " in out["srt"].decode()
    assert "<v Part 1>" in out["vtt"].decode()
    data = json.loads(out["json"])
    assert data["parts"] == 2 and data["segments"][0]["part"] == 1
    assert job.transcript is not None and set(job.written) == set(job.outputs)
    work = paths.user_dir / "work"
    assert not work.exists() or not any(work.rglob("notes.tmp"))


def test_with_the_option_off_nothing_changes(tmp_path, paths, native) -> None:  # noqa: F811
    behaviour = Behaviour()
    plain = run(tmp_path, paths, behaviour, on=False, out="a")
    assert behaviour.seen == [] and plain.transcript is None
    reference = Job(tmp_path / "in" / "talk.wav")
    options = BatchOptions(
        "tiny", tmp_path / "b", formats=("txt", "srt", "vtt", "json"), backend="cpu"
    )
    with extensions.use(extensions.Extensions()):
        Coordinator(paths, Registry(tmp_path / "models")).run_batch(
            [reference], options, cancel=threading.Event()
        )
    for fmt, content in outputs(reference).items():
        if fmt != "json":
            assert outputs(plain)[fmt] == content


@pytest.mark.parametrize("model", ["missing", "corrupt"])
def test_a_missing_model_or_failed_stage_still_saves_the_file(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
    model,
) -> None:
    for behaviour, registry_model in ((Behaviour(), model), (Behaviour(), "installed")):
        if registry_model == "installed":
            behaviour.mode = "fail"
        job = run(tmp_path, paths, behaviour, model=registry_model, out=registry_model)
        assert job.status == JobStatus.DONE and job.failure is None
        assert job.stage_failed == "Done, without notes"
        assert "Part" not in outputs(job)["txt"].decode() and job.transcript is None


def test_a_cancelled_stage_cancels_the_file(tmp_path, paths, native) -> None:  # noqa: F811
    behaviour = Behaviour()
    behaviour.mode = "cancel"
    job = run(tmp_path, paths, behaviour)
    assert job.status == JobStatus.CANCELLED and job.outputs == []
    work = paths.user_dir / "work"
    assert not work.exists() or not any(work.iterdir())


def test_options_are_saved_only_while_on_and_dropped_when_not_installed(tmp_path) -> None:
    state = tmp_path / "queue.json"
    on = BatchOptions("tiny", tmp_path / "out", extension_options=frozenset({NOTES}))
    with extensions.use(notes(Behaviour())):
        save_batch(state, on, [Job(tmp_path / "a.wav")])
        loaded = load_batch(state)
    assert loaded is not None and loaded[0].extension_options == {NOTES}
    assert json.loads(state.read_text())["options"]["extension_options"] == [NOTES]
    with extensions.use(extensions.Extensions()):
        loaded = load_batch(state)
        assert loaded is not None and loaded[0].extension_options == frozenset()
        save_batch(state, BatchOptions("tiny", tmp_path / "out"), [Job(tmp_path / "a.wav")])
    assert "extension_options" not in json.loads(state.read_text())["options"]


def test_extension_models_come_from_their_own_catalog_file(tmp_path) -> None:
    shutil.copyfile(ROOT / "resources/models.json", tmp_path / "models.json")
    entry = {
        "id": MODEL,
        "file_name": "dusty-notes.onnx",
        "size_bytes": len(CONTENT),
        "sha256": hashlib.sha256(CONTENT).hexdigest(),
        "url": "https://github.com/dusty-corporation/dusty/releases/download/x/dusty-notes.onnx",
    }
    (tmp_path / "notes-models.json").write_text(
        json.dumps({"schema_version": 1, "kind": "extension", "models": [entry]}), encoding="utf-8"
    )
    with extensions.use(notes(Behaviour())):
        registry = ModelRegistry(load_manifest(tmp_path / "models.json"), tmp_path)
    with extensions.use(extensions.Extensions()):
        assert load_manifest(tmp_path / "models.json").extra == {}
    # A catalog file that is not there leaves its model out.
    (tmp_path / "notes-models.json").rename(tmp_path / "elsewhere.json")
    with extensions.use(notes(Behaviour())):
        assert load_manifest(tmp_path / "models.json").extra == {}
    (tmp_path / "elsewhere.json").rename(tmp_path / "notes-models.json")
    with pytest.raises(ModelMissing):
        registry.extra_path(MODEL)
    (tmp_path / "dusty-notes.onnx").write_bytes(CONTENT)
    assert registry.extra_path(MODEL) == tmp_path / "dusty-notes.onnx"
    registry.invalidate(file_name="dusty-notes.onnx")
    for damage in ({"file_name": "../x.onnx"}, {"id": "other"}, {"sha256": "0"}):
        (tmp_path / "notes-models.json").write_text(
            json.dumps(extension_catalog(entry | damage)), encoding="utf-8"
        )
        with extensions.use(notes(Behaviour())), pytest.raises(ValueError):
            load_manifest(tmp_path / "models.json")


def test_helpers_are_approved_executables(monkeypatch, tmp_path) -> None:
    from dusty.platform.process import approved_executable
    from dusty.runtime_paths import resolve_helper_command

    app = tmp_path / "Dusty.app/Contents/MacOS/Dusty"
    command = resolve_helper_command("dusty-notes", "dusty_notes", frozen=True, executable=app)
    # The frozen helper is the program itself; on Windows its name ends in .exe.
    program = "dusty-notes.exe" if sys.platform == "win32" else "dusty-notes"
    assert command[0].endswith(program) and "-m" not in command
    source = resolve_helper_command("dusty-notes", "dusty_notes", frozen=False, platform="win32")
    assert source[1:] == ["-m", "dusty_notes"]
    helper = tmp_path / "helper/dusty-notes"
    helper.parent.mkdir()
    helper.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        "dusty.runtime_paths.resolve_helper_command", lambda name, module: [str(helper)]
    )
    with extensions.use(extensions.Extensions()), pytest.raises(ValueError):
        approved_executable(helper)
    with extensions.use(notes(Behaviour())):
        assert approved_executable(helper) == helper.resolve()


def window(qtbot, tmp_path: Path, found: extensions.Extensions, installed=()):
    from dusty.app.window import MainWindow
    from dusty.app.workers import Prepared
    from dusty.runtime_paths import resolve_paths

    dev = resolve_paths(repo_root=ROOT, frozen=False)
    # The bundled resources plus the made up extension's catalog file.
    resources = tmp_path / "resources"
    shutil.copytree(dev.resources_dir, resources)
    entry = {"id": MODEL, "file_name": "dusty-notes.onnx", "size_bytes": 1, "sha256": "0" * 64}
    (resources / "notes-models.json").write_text(
        json.dumps({"schema_version": 1, "kind": "extension", "models": [entry]}), encoding="utf-8"
    )
    user = RuntimePaths(dev.bin_dir, dev.models_dir, resources, tmp_path / "user")
    with extensions.use(found):
        view = MainWindow(user, interactive=False)
    qtbot.addWidget(view)
    view.apply_prepared(
        Prepared(
            ("tiny",),
            False,
            {"schema_version": 1, "welcome_seen": True, "model_id": "tiny"},
            vad_installed=True,
            extra_installed=installed,
        )
    )
    view.output_dir = tmp_path / "out"
    view.show()
    view._refresh()
    return view


def test_without_extensions_the_window_has_no_extra_option(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, extensions.Extensions())
    assert view.extension_boxes == {}
    assert view.batch_options().extension_options == frozenset()
    assert view._save_settings() and "notes" not in view.settings


def test_an_option_reaches_settings_summary_and_the_batch(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, notes(Behaviour()), installed=(MODEL,))
    box = view.extension_boxes[NOTES]
    assert not box.isChecked() and box.isEnabled() and box.accessibleName() == "Add notes"
    box.setChecked(True)
    assert view.batch_options().extension_options == {NOTES}
    assert "notes added" in view.choices_summary.text()
    assert view._save_settings() and view.settings["extension_options"] == [NOTES]


def test_settings_hold_options_only_while_on_under_their_own_key(qtbot, tmp_path) -> None:
    from dusty.queue.storage import load_settings

    found = notes(Behaviour())
    view = window(qtbot, tmp_path, found, installed=(MODEL,))
    file = view.paths.user_dir / "settings.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    # An option of an extension not installed here is kept as it was.
    view.settings["extension_options"] = ["elsewhere"]
    file.write_text(json.dumps(view.settings), encoding="utf-8")
    view.extension_boxes[NOTES].setChecked(True)
    assert view._save_settings()
    saved = load_settings(file)
    assert saved["extension_options"] == ["elsewhere", NOTES]
    assert NOTES not in saved and saved["vad"] is False
    fresh = window(qtbot, tmp_path / "again", found, installed=(MODEL,))
    assert not fresh.extension_boxes[NOTES].isChecked()
    fresh._apply_settings(dict(saved))
    assert fresh.extension_boxes[NOTES].isChecked()
    view.extension_boxes[NOTES].setChecked(False)
    view.settings.pop("extension_options")
    file.write_text(json.dumps(view.settings), encoding="utf-8")
    assert view._save_settings() and "extension_options" not in load_settings(file)


def test_a_resumed_batch_keeps_its_extension_options(qtbot, tmp_path) -> None:
    """A saved batch holds its options as a frozenset; resuming it switches them on again."""
    view = window(qtbot, tmp_path, notes(Behaviour()), installed=(MODEL,))
    options = BatchOptions("tiny", tmp_path / "out", extension_options=frozenset({NOTES}))
    view.restore_batch(options, [Job(tmp_path / "a.wav")])
    assert view.extension_boxes[NOTES].isChecked()
    assert view.batch_options().extension_options == {NOTES}


@pytest.mark.parametrize("value", ["notes", [1], {"notes": True}])
def test_damaged_saved_extension_options_are_refused(tmp_path, value) -> None:
    from dusty.queue.storage import load_settings

    file = tmp_path / "settings.json"
    file.write_text(json.dumps({"schema_version": 1, "extension_options": value}))
    assert "extension_options" not in load_settings(file)
    assert list(tmp_path.glob("settings.json.corrupt-*"))


def test_an_unsupported_option_is_disabled_and_off(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, notes(Behaviour(), supported=False), installed=(MODEL,))
    view.extension_boxes[NOTES].setChecked(True)
    view._refresh()
    assert not view.extension_boxes[NOTES].isEnabled()
    assert view.extension_unavailable[NOTES].isVisibleTo(view.options_dialog)
    assert view.batch_options().extension_options == frozenset()


def test_an_option_waits_for_its_model(qtbot, tmp_path, monkeypatch) -> None:
    view = window(qtbot, tmp_path, notes(Behaviour()))
    view.model.set_jobs([Job(tmp_path / "a.wav")])
    view.extension_boxes[NOTES].setChecked(True)
    view._refresh()
    assert not view.start_button.isEnabled()
    assert view.start_hint.text() == "Download notes first."
    assert view.download_recommended_button.text() == "Download notes"
    targets: list[str | None] = []
    monkeypatch.setattr(
        view, "open_model_manager", lambda *, focus_id=None: targets.append(focus_id)
    )
    view.download_recommended()
    assert targets == [MODEL]


def test_actions_are_offered_for_a_finished_file_of_this_session(qtbot, tmp_path) -> None:
    ran: list[Job] = []
    found = notes(Behaviour())
    found.actions.append(
        extensions.Action(
            "Check notes",
            lambda job: job.transcript is not None,
            lambda view, job, options: ran.append(job),
            default=True,
        )
    )
    view = window(qtbot, tmp_path, found)
    job = Job(tmp_path / "a.wav", status=JobStatus.DONE)
    view.model.set_jobs([job])
    view.table.selectRow(0)
    assert view._job_actions() == (None, [])
    job.written = {tmp_path / "a.txt": "0" * 64}
    view._finished_options[job.id] = BatchOptions("tiny", tmp_path / "out")
    assert view._job_actions() == (job, [])
    job.transcript = Transcript((), "en", "transcribe", "tiny", "cpu", 1.0)
    chosen, actions = view._job_actions()
    assert chosen is job and [item.label for item in actions] == ["Check notes"]
    view._table_details(view.model.index(0, 0))
    assert ran == [job]


def test_the_list_shows_the_stage_status_and_failure(tmp_path) -> None:
    from dusty.app.table import QueueModel

    model = QueueModel()
    working = Job(tmp_path / "a.wav", status=JobStatus.PROCESSING, progress=0.4)
    working.stage_status = "Adding notes"
    failed = Job(tmp_path / "b.wav", status=JobStatus.DONE)
    failed.stage_failed = "Done, without notes"
    model.set_jobs([working, failed])
    assert model.data(model.index(0, 2)) == "Adding notes"
    assert model.data(model.index(1, 2)) == "Done, without notes"


def test_a_stage_that_adds_nothing_keeps_no_transcript(tmp_path, paths, native) -> None:  # noqa: F811
    behaviour = Behaviour()
    behaviour.mode = "nothing"
    job = run(tmp_path, paths, behaviour)
    assert job.status == JobStatus.DONE and behaviour.seen
    assert job.transcript is None and job.stage_failed is None


def test_an_unsupported_option_never_runs_even_from_a_restored_queue(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    behaviour = Behaviour()
    unsupported = notes(behaviour, supported=False)
    job = run(tmp_path, paths, behaviour, found=unsupported)
    assert job.status == JobStatus.DONE and behaviour.seen == []
    assert job.stage_failed is None and "Part" not in outputs(job)["txt"].decode()
    state = tmp_path / "queue.json"
    on = BatchOptions("tiny", tmp_path / "out", extension_options=frozenset({NOTES}))
    with extensions.use(unsupported):
        save_batch(state, on, [Job(tmp_path / "a.wav")])
        loaded = load_batch(state)
    assert loaded is not None and loaded[0].extension_options == frozenset()


def test_the_downloader_takes_dusty_model_files_only_from_extension_catalogs(tmp_path) -> None:
    from dusty_fetch.downloader import FetchError, HostPolicy, load_asset

    entry = {
        "id": MODEL,
        "file_name": "dusty-notes.onnx",
        "size_bytes": len(CONTENT),
        "sha256": hashlib.sha256(CONTENT).hexdigest(),
        "url": "https://github.com/dusty-corporation/dusty/releases/download/x/dusty-notes.onnx",
    }
    catalog = tmp_path / "notes-models.json"
    catalog.write_text(json.dumps({"schema_version": 1, "kind": "extension", "models": [entry]}))
    assert load_asset(catalog, MODEL, HostPolicy()).file_name == "dusty-notes.onnx"
    # The bundled manifest takes ggml-*.bin files only, as in 1.2.0.
    manifest = json.loads((ROOT / "resources/models.json").read_text(encoding="utf-8"))
    manifest["models"].append(entry)
    (tmp_path / "models.json").write_text(json.dumps(manifest))
    with pytest.raises(FetchError):
        load_asset(tmp_path / "models.json", MODEL, HostPolicy())
    # And an extension catalog takes no ggml files.
    bin_entry = entry | {"file_name": "ggml-notes.bin"}
    catalog.write_text(json.dumps(extension_catalog(bin_entry)))
    with pytest.raises(FetchError):
        load_asset(catalog, MODEL, HostPolicy())
    # A GGML model for an extension engine keeps the dusty- prefix (ADR 0040, the engine
    # slot), so it never takes a bundled model's name; the bundled manifest refuses it.
    engine_entry = entry | {"file_name": "dusty-notes.bin"}
    catalog.write_text(json.dumps(extension_catalog(engine_entry)))
    assert load_asset(catalog, MODEL, HostPolicy()).file_name == "dusty-notes.bin"
    manifest["models"][-1] = engine_entry
    (tmp_path / "models.json").write_text(json.dumps(manifest))
    with pytest.raises(FetchError):
        load_asset(tmp_path / "models.json", MODEL, HostPolicy())
    for name in ("dusty-notes.exe", "dusty-notes.bin.exe", "../dusty-notes.bin", "Dusty-notes.bin"):
        catalog.write_text(json.dumps(extension_catalog(entry | {"file_name": name})))
        with pytest.raises(FetchError):
            load_asset(catalog, MODEL, HostPolicy())


def test_an_option_reason_may_change_while_dusty_runs(qtbot, tmp_path) -> None:
    state = {"reason": "First reason."}
    found = notes(Behaviour(), supported=False)
    found.options[0] = replace(found.options[0], unsupported=lambda: state["reason"])
    view = window(qtbot, tmp_path, found, installed=(MODEL,))
    label = view.extension_unavailable[NOTES]
    assert (
        label.text() == "First reason." and extensions.reason(found.options[0]) == "First reason."
    )
    state["reason"] = "Second reason."
    view._refresh()
    assert label.text() == "Second reason."


def test_about_lines_and_help_commands_come_from_extensions(qtbot, tmp_path, monkeypatch) -> None:
    from dusty.app import dialogs

    ran: list[object] = []
    found = notes(Behaviour())
    found.about.append(lambda: "Notes edition")
    found.about.append(lambda: None)
    found.commands.append(extensions.Command("Notes settings...", lambda view: ran.append(view)))
    view = window(qtbot, tmp_path, found)
    assert [action.text() for action in view.extension_commands] == ["Notes settings..."]
    view.extension_commands[0].trigger()
    assert ran == [view]
    shown: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        dialogs.AboutDialog, "exec", lambda dialog: shown.append(about_texts(dialog)) or 0
    )
    view.show_about()
    assert shown and shown[0][1] == "Notes edition" and None not in shown[0]


def test_without_extensions_help_and_about_are_as_before(qtbot, tmp_path, monkeypatch) -> None:
    from dusty.app import dialogs
    from dusty.app import messages as M

    view = window(qtbot, tmp_path, extensions.Extensions())
    assert view.extension_commands == []
    shown: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        dialogs.AboutDialog, "exec", lambda dialog: shown.append(about_texts(dialog)) or 0
    )
    view.show_about()
    assert shown[0][1] == M.ABOUT_DESCRIPTION


def about_texts(dialog) -> tuple[str, ...]:
    from PySide6.QtWidgets import QLabel

    return tuple(label.text() for label in dialog.findChildren(QLabel))


def test_an_engine_hint_steers_only_its_languages_while_its_option_is_on(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
    monkeypatch,
) -> None:
    from dusty.engine import whisper
    from dusty.queue.coordinator import engine_prompt

    found = notes(Behaviour())
    found.stages.clear()
    hint = extensions.EngineHint(NOTES, frozenset({"fr"}), "Euh.", carry=True)
    found.engine_hints.append(hint)
    on = frozenset({NOTES})
    with extensions.use(found):
        base = BatchOptions("tiny", tmp_path, language="fr")
        assert engine_prompt(base) == ("", False)
        steered = replace(base, extension_options=on)
        assert engine_prompt(steered) == ("Euh.", True)
        # The user's hints are used exactly as before, and the hint is left out.
        hinted = replace(steered, prompt="Mill Street")
        assert engine_prompt(hinted) == ("Mill Street", False)
        assert engine_prompt(replace(hinted, prompt="  ")) == ("Euh.", True)
        english = replace(steered, language="en")
        assert engine_prompt(english) == ("", False)
    with extensions.use(notes(Behaviour(), supported=False)) as locked:
        locked.engine_hints.append(hint)
        assert engine_prompt(steered) == ("", False)
    seen: list[list[str]] = []
    real = whisper.run_job_process
    monkeypatch.setattr(
        whisper, "run_job_process", lambda args, **kw: seen.append(list(args)) or real(args, **kw)
    )
    source = tmp_path / "in" / "talk.wav"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"RIFF public fixture stand-in")
    runs = (
        (found, steered),
        (found, hinted),
        (found, replace(hinted, extension_options=frozenset())),
        (extensions.Extensions(), replace(hinted, extension_options=frozenset())),
    )
    for active, options in runs:
        with extensions.use(active):
            Coordinator(paths, Registry(tmp_path / "models")).run_batch(
                [Job(source)],
                replace(options, output_dir=tmp_path / f"out{len(seen)}"),
                cancel=threading.Event(),
            )
    carried, with_hints, option_off, bare = seen

    def same_job(args: list[str]) -> list[str]:
        return [re.sub(r"job-[0-9a-f-]+|out[-\w]*", "*", arg) for arg in args]

    # The user's hints reach the engine exactly as with no add-ons (Dusty 1.2.0),
    # with the option on or off.
    assert same_job(with_hints) == same_job(bare) == same_job(option_off)
    assert bare[bare.index("--prompt") + 1] == "Mill Street"
    assert "--carry-initial-prompt" not in bare
    assert carried[carried.index("--prompt") :][:3] == [
        "--prompt",
        "Euh.",
        "--carry-initial-prompt",
    ]


def test_engine_prompts_are_never_logged(tmp_path, caplog, monkeypatch) -> None:
    import logging

    # Another test may have configured Dusty's file log, which stops propagation.
    monkeypatch.setattr(logging.getLogger("dusty"), "propagate", True)

    from dusty.queue.coordinator import engine_prompt

    found = notes(Behaviour())
    hint = extensions.EngineHint(NOTES, frozenset({"fr"}), "Secret filler.", True)
    found.engine_hints.append(hint)
    caplog.set_level(logging.DEBUG)
    with extensions.use(found):
        options = BatchOptions(
            "tiny", tmp_path, language="fr", extension_options=frozenset({NOTES})
        )
        assert engine_prompt(options) == ("Secret filler.", True)
        hinted = replace(options, prompt="Private name")
        assert engine_prompt(hinted) == ("Private name", False)
    assert "Private" not in caplog.text and "Secret" not in caplog.text


# A bundled extension model: shipped next to its catalog file, never downloaded.
NOTICE = {
    "title": "Notes model",
    "license": "MIT",
    "copyright": "Copyright the notes authors",
    "source": "https://example.org/notes",
    "licenses": "notes-licenses",
}


def bundled_entry() -> dict:
    return {
        "id": MODEL,
        "file_name": "dusty-notes.onnx",
        "size_bytes": len(CONTENT),
        "sha256": hashlib.sha256(CONTENT).hexdigest(),
        "bundled": dict(NOTICE),
    }


def bundled_resources(folder: Path, entry: dict) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "resources/models.json", folder / "models.json")
    (folder / "notes-models.json").write_text(
        json.dumps(extension_catalog(entry)), encoding="utf-8"
    )
    return folder


def test_a_bundled_model_is_verified_where_it_ships_and_never_listed(tmp_path) -> None:
    from dusty.app.model_manager import bundled_ids, model_files

    resources = bundled_resources(tmp_path / "resources", bundled_entry())
    models = tmp_path / "models"
    models.mkdir()
    with extensions.use(notes(Behaviour())):
        registry = ModelRegistry(load_manifest(resources / "models.json"), models)
    item = registry.manifest.extra[MODEL]
    assert item.folder == resources and item.notice is not None
    assert item.notice.licenses == "notes-licenses"
    # A copy in the models folder is not the bundled one.
    (models / "dusty-notes.onnx").write_bytes(CONTENT)
    with pytest.raises(ModelMissing):
        registry.extra_path(MODEL)
    (resources / "dusty-notes.onnx").write_bytes(b"x" * len(CONTENT))
    with pytest.raises(ModelCorrupt):
        registry.extra_path(MODEL)
    (resources / "dusty-notes.onnx").write_bytes(CONTENT)
    registry.invalidate(file_name="dusty-notes.onnx")
    assert registry.extra_path(MODEL) == resources / "dusty-notes.onnx"
    # The model manager neither downloads nor removes it.
    assert bundled_ids(registry) == {MODEL}
    assert MODEL not in model_files(registry)


@pytest.mark.parametrize(
    "damage",
    [
        {"url": "https://github.com/dusty-corporation/dusty/releases/download/x/n.onnx"},
        {"bundled": {key: value for key, value in NOTICE.items() if key != "license"}},
        {"bundled": NOTICE | {"licenses": "../elsewhere"}},
        {"bundled": NOTICE | {"title": " "}},
        {"bundled": "yes"},
    ],
)
def test_a_damaged_bundled_entry_is_refused(tmp_path, damage) -> None:
    resources = bundled_resources(tmp_path, bundled_entry() | damage)
    with extensions.use(notes(Behaviour())), pytest.raises(ValueError):
        load_manifest(resources / "models.json")


def bundled_window(qtbot, tmp_path: Path, installed=()):
    from dusty.app.window import MainWindow
    from dusty.app.workers import Prepared
    from dusty.runtime_paths import resolve_paths

    dev = resolve_paths(repo_root=ROOT, frozen=False)
    resources = tmp_path / "resources"
    shutil.copytree(dev.resources_dir, resources)
    bundled_resources(resources, bundled_entry())
    user = RuntimePaths(dev.bin_dir, dev.models_dir, resources, tmp_path / "user")
    found = notes(Behaviour())
    with extensions.use(found):
        view = MainWindow(user, interactive=False)
    qtbot.addWidget(view)
    view.apply_prepared(
        Prepared(
            ("tiny",),
            False,
            {"schema_version": 1, "welcome_seen": True, "model_id": "tiny"},
            vad_installed=True,
            extra_installed=installed,
        )
    )
    view.output_dir = tmp_path / "out"
    view.show()
    view._refresh()
    return view


def test_a_missing_bundled_model_stops_start_and_offers_no_download(qtbot, tmp_path) -> None:
    view = bundled_window(qtbot, tmp_path)
    view.model.set_jobs([Job(tmp_path / "a.wav")])
    view.extension_boxes[NOTES].setChecked(True)
    view._refresh()
    assert not view.start_button.isEnabled()
    assert view.start_hint.text() == "Download notes first."
    assert not view.download_recommended_button.isVisibleTo(view)


def test_a_bundled_model_stays_ready_when_the_model_manager_reports(qtbot, tmp_path) -> None:
    view = bundled_window(qtbot, tmp_path, installed=(MODEL,))
    view.model.set_jobs([Job(tmp_path / "a.wav")])
    view.extension_boxes[NOTES].setChecked(True)
    view._models_changed({"tiny": "installed"})
    assert MODEL in view.extra_installed and view.start_button.isEnabled()


def test_the_app_builds_ship_a_bundled_model_only_as_its_catalog_pins(
    tmp_path, monkeypatch
) -> None:
    from tools.extension_files import (
        bundled_model_findings,
        bundled_models,
        copy_bundled_models,
        extension_model_files,
    )

    source = bundled_resources(tmp_path / "source", bundled_entry())
    monkeypatch.setattr(extensions, "loaded", lambda: notes(Behaviour()))
    (model,) = bundled_models(source)
    assert (model.path, model.notice.license) == ("dusty-notes.onnx", "MIT")
    # A bundled model is not on the never-bundle list; a downloaded one would be.
    assert extension_model_files(source) == set()
    app, licenses = tmp_path / "app", tmp_path / "app-licenses"
    bundled_resources(app, bundled_entry())
    assert bundled_model_findings(app, licenses) == ["Bundled model is missing: dusty-notes.onnx"]
    (source / "dusty-notes.onnx").write_bytes(CONTENT)
    (source / "notes-licenses").mkdir()
    (source / "notes-licenses/LICENSE").write_text("MIT text", encoding="utf-8")
    copy_bundled_models(source, app, licenses)
    assert bundled_model_findings(app, licenses) == []
    assert (licenses / "models" / MODEL / "LICENSE").read_text(encoding="utf-8") == "MIT text"
    (app / "dusty-notes.onnx").write_bytes(b"x" * len(CONTENT))
    assert bundled_model_findings(app, licenses) == [
        "Bundled model differs from its catalog: dusty-notes.onnx"
    ]
    (app / "notes-models.json").unlink()
    assert bundled_model_findings(app, licenses) == [
        "Extension model catalog is missing: notes-models.json"
    ]


def test_without_extensions_the_builds_bundle_no_model(tmp_path, monkeypatch) -> None:
    from tools.extension_files import bundled_model_findings, bundled_models

    monkeypatch.setattr(extensions, "loaded", lambda: extensions.Extensions())
    assert bundled_models(ROOT / "resources") == []
    assert bundled_model_findings(tmp_path, tmp_path) == []


def test_the_window_shows_an_extensions_name_or_dustys(qtbot, tmp_path) -> None:
    plain = window(qtbot, tmp_path / "plain", extensions.Extensions())
    assert plain.windowTitle() == "Dusty" and plain.title.text() == "Dusty"
    named = extensions.Extensions(name="Notes Dusty")
    view = window(qtbot, tmp_path / "named", named)
    assert view.windowTitle() == "Notes Dusty" and view.title.text() == "Notes Dusty"


def test_about_shows_an_extensions_name_or_dustys(qtbot) -> None:
    from PySide6.QtWidgets import QLabel

    from dusty.app import messages as M
    from dusty.app.dialogs import AboutDialog

    plain = AboutDialog("9.9.9", lambda: None)
    qtbot.addWidget(plain)
    lines = [label.text() for label in plain.findChildren(QLabel)]
    assert plain.windowTitle() == M.ABOUT == "About Dusty" and "Dusty 9.9.9" in lines
    named = AboutDialog("9.9.9", lambda: None, name="Notes Dusty")
    qtbot.addWidget(named)
    lines = [label.text() for label in named.findChildren(QLabel)]
    assert named.windowTitle() == "About Notes Dusty" and "Notes Dusty 9.9.9" in lines
    assert "Dusty 9.9.9" not in lines


def test_the_help_menu_about_entry_carries_the_name(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, extensions.Extensions(name="Notes Dusty"))
    assert view.about_action.text() == "About Notes Dusty"
    plain = window(qtbot, tmp_path / "plain", extensions.Extensions())
    assert plain.about_action.text() == "About Dusty"


# A list under the notes option: how many parts to label.
PARTS = extensions.Choice(
    key="notes_parts",
    label="Parts",
    help="How many parts to label.",
    values=(("any", "Any number"), ("2", "Two"), ("3", "Three")),
    summary="{value} parts",
)


def with_parts(found: extensions.Extensions) -> extensions.Extensions:
    found.options[0] = replace(found.options[0], choice=PARTS)
    return found


def test_a_choice_is_held_as_key_and_value_only_away_from_its_default() -> None:
    assert extensions.held(PARTS, "any") is None
    assert extensions.held(PARTS, "2") == "notes_parts=2"
    assert extensions.chosen(PARTS, {NOTES, "notes_parts=3"}) == "3"
    assert extensions.chosen(PARTS, {"notes_parts=9", "notes_parts"}) == "any"
    assert extensions.chosen(PARTS, set()) == "any"
    found = with_parts(notes(Behaviour()))
    assert found.choice_of("notes_parts=2") is found.options[0]
    for entry in ("notes_parts=9", "notes_parts", NOTES, "other=2"):
        assert found.choice_of(entry) is None
    assert extensions.Extensions().choice_of("notes_parts=2") is None


def test_a_saved_queue_keeps_a_choice_only_with_its_option(tmp_path) -> None:
    state = tmp_path / "queue.json"

    def saved_and_loaded(held: set[str], found: extensions.Extensions) -> frozenset[str]:
        options = BatchOptions("tiny", tmp_path / "out", extension_options=frozenset(held))
        with extensions.use(with_parts(notes(Behaviour()))):
            save_batch(state, options, [Job(tmp_path / "a.wav")])
        with extensions.use(found):
            loaded = load_batch(state)
        assert loaded is not None
        return loaded[0].extension_options

    parts = with_parts(notes(Behaviour()))
    assert saved_and_loaded({NOTES, "notes_parts=2"}, parts) == {NOTES, "notes_parts=2"}
    assert json.loads(state.read_text())["options"]["extension_options"] == [
        NOTES,
        "notes_parts=2",
    ]
    assert saved_and_loaded({"notes_parts=2"}, parts) == frozenset()
    assert saved_and_loaded({NOTES, "notes_parts=9"}, parts) == {NOTES}
    unsupported = with_parts(notes(Behaviour(), supported=False))
    assert saved_and_loaded({NOTES, "notes_parts=2"}, unsupported) == frozenset()
    assert saved_and_loaded({NOTES, "notes_parts=2"}, extensions.Extensions()) == frozenset()


def test_a_stage_gets_the_batch_choices(tmp_path, paths, native) -> None:  # noqa: F811
    behaviour = Behaviour()
    job = run(
        tmp_path, paths, behaviour, found=with_parts(notes(behaviour)), held={"notes_parts=3"}
    )
    assert job.status == JobStatus.DONE
    assert extensions.chosen(PARTS, behaviour.seen[0].extension_options) == "3"


def test_without_a_choice_the_window_shows_no_list(qtbot, tmp_path) -> None:
    assert window(qtbot, tmp_path, extensions.Extensions()).extension_choices == {}
    assert window(qtbot, tmp_path / "b", notes(Behaviour())).extension_choices == {}


def test_a_choice_follows_its_option_into_the_batch_summary_and_settings(qtbot, tmp_path) -> None:
    from dusty.queue.storage import load_settings

    found = with_parts(notes(Behaviour()))
    view = window(qtbot, tmp_path, found, installed=(MODEL,))
    parts = view.extension_choices[NOTES]
    assert parts.accessibleName() == "Parts" and parts.currentData() == "any"
    assert not parts.isEnabled()
    parts.setCurrentIndex(parts.findData("2"))
    # While the option is off, the batch has neither, but settings remember the list.
    assert view.batch_options().extension_options == frozenset()
    assert "2 parts" not in view.choices_summary.text()
    view.extension_boxes[NOTES].setChecked(True)
    assert parts.isEnabled()
    assert view.batch_options().extension_options == {NOTES, "notes_parts=2"}
    assert "notes added, 2 parts" in view.choices_summary.text()
    file = view.paths.user_dir / "settings.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    # A stale value of this list goes; another extension's entry stays.
    view.settings["extension_options"] = ["notes_parts=9", "elsewhere=4"]
    file.write_text(json.dumps(view.settings), encoding="utf-8")
    assert view._save_settings()
    assert load_settings(file)["extension_options"] == ["elsewhere=4", NOTES, "notes_parts=2"]
    fresh = window(qtbot, tmp_path / "again", found, installed=(MODEL,))
    fresh._apply_settings(dict(load_settings(file)))
    assert fresh.extension_choices[NOTES].currentData() == "2"
    parts.setCurrentIndex(parts.findData("any"))
    assert view.batch_options().extension_options == {NOTES}
    assert view._save_settings()
    assert load_settings(file)["extension_options"] == ["elsewhere=4", NOTES]


def test_a_resumed_batch_keeps_its_choice(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, with_parts(notes(Behaviour())), installed=(MODEL,))
    options = BatchOptions(
        "tiny", tmp_path / "out", extension_options=frozenset({NOTES, "notes_parts=3"})
    )
    view.restore_batch(options, [Job(tmp_path / "a.wav")])
    assert view.extension_choices[NOTES].currentData() == "3"
    assert view.batch_options().extension_options == {NOTES, "notes_parts=3"}
    view.restore_batch(
        BatchOptions("tiny", tmp_path / "out", extension_options=frozenset({NOTES})),
        [Job(tmp_path / "a.wav")],
    )
    assert view.extension_choices[NOTES].currentData() == "any"


def test_an_unsupported_option_disables_its_choice(qtbot, tmp_path) -> None:
    found = with_parts(notes(Behaviour(), supported=False))
    view = window(qtbot, tmp_path, found, installed=(MODEL,))
    view.extension_boxes[NOTES].setChecked(True)
    view.extension_choices[NOTES].setCurrentIndex(2)
    view._refresh()
    assert not view.extension_choices[NOTES].isEnabled()
    assert view.batch_options().extension_options == frozenset()


# An option usable only with notes on: tags for the parts too.
TAGS = "notes_tags"


def with_tags(found: extensions.Extensions, behaviour: Behaviour | None = None):
    found.options.append(
        extensions.Option(
            key=TAGS,
            row="",
            label="Add tags",
            help="Tags each part.",
            summary="tags added",
            unsupported="Not on this computer.",
            supported=lambda: True,
            requires=NOTES,
        )
    )
    if behaviour is not None:

        def run(given: extensions.StageInput):
            behaviour.seen.append(given)
            return given.transcript

        found.stages.append(extensions.Stage(TAGS, "Adding tags", "Done", run))
    return found


def test_an_option_that_requires_another_waits_for_it(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, with_tags(notes(Behaviour())), installed=(MODEL,))
    box = view.extension_boxes[TAGS]
    box.setChecked(True)
    view._refresh()
    assert not box.isEnabled()
    assert view.batch_options().extension_options == frozenset()
    assert "tags added" not in view.choices_summary.text()
    view.extension_boxes[NOTES].setChecked(True)
    assert box.isEnabled()
    assert view.batch_options().extension_options == {NOTES, TAGS}
    assert "notes added, tags added" in view.choices_summary.text()
    # Settings keep the box as the user left it.
    view.extension_boxes[NOTES].setChecked(False)
    assert view._save_settings() and view.settings["extension_options"] == [TAGS]


def test_a_saved_queue_drops_an_option_whose_required_option_is_gone(tmp_path) -> None:
    state = tmp_path / "queue.json"

    def saved_and_loaded(held: set[str], found: extensions.Extensions) -> frozenset[str]:
        options = BatchOptions("tiny", tmp_path / "out", extension_options=frozenset(held))
        with extensions.use(with_tags(notes(Behaviour()))):
            save_batch(state, options, [Job(tmp_path / "a.wav")])
        with extensions.use(found):
            loaded = load_batch(state)
        assert loaded is not None
        return loaded[0].extension_options

    both = {NOTES, TAGS}
    assert saved_and_loaded(both, with_tags(notes(Behaviour()))) == both
    assert saved_and_loaded({TAGS}, with_tags(notes(Behaviour()))) == frozenset()
    unsupported = with_tags(notes(Behaviour(), supported=False))
    assert saved_and_loaded(both, unsupported) == frozenset()


def test_a_stage_whose_required_option_is_off_never_runs(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    behaviour = Behaviour()
    found = with_tags(notes(behaviour), behaviour)
    job = run(tmp_path, paths, behaviour, on=False, found=found, held={TAGS})
    assert job.status == JobStatus.DONE and behaviour.seen == []
    job = run(tmp_path, paths, behaviour, out="b", found=found, held={TAGS})
    assert [given.extension_options for given in behaviour.seen] == [frozenset({NOTES, TAGS})] * 2


# An option that excludes others while on: notes labelled as a whole, needing notes,
# leave out the tags option with its list, and the notes option's own list of parts.
WHOLE = "notes_whole"
TAG_STYLE = extensions.Choice(
    key="notes_tag_style",
    label="Tag style",
    help="How tags look.",
    values=(("short", "Short"), ("long", "Long")),
    summary="{value} tags",
)


def with_whole(found: extensions.Extensions, *, supported: bool = True):
    """Parts under notes, tags with a list, and the whole option that excludes them."""
    with_parts(found)
    tags = found.option(TAGS)
    assert tags is not None
    found.options[found.options.index(tags)] = replace(tags, choice=TAG_STYLE)
    found.options.append(
        extensions.Option(
            key=WHOLE,
            row="",
            label="Label as a whole",
            help="Labels the notes as a whole.",
            summary="labelled as a whole",
            unsupported="Not on this computer.",
            supported=lambda: supported,
            requires=NOTES,
            excludes=(TAGS, PARTS.key),
        )
    )
    return found


def test_excluded_boxes_and_lists_are_disabled_while_the_excluding_option_is_on(
    qtbot, tmp_path
) -> None:
    found = with_whole(with_tags(notes(Behaviour())))
    view = window(qtbot, tmp_path, found, installed=(MODEL,))
    box, parts = view.extension_boxes[NOTES], view.extension_choices[NOTES]
    tags, style = view.extension_boxes[TAGS], view.extension_choices[TAGS]
    whole = view.extension_boxes[WHOLE]
    box.setChecked(True)
    tags.setChecked(True)
    parts.setCurrentIndex(parts.findData("2"))
    style.setCurrentIndex(style.findData("long"))
    view._refresh()
    assert all(widget.isEnabled() for widget in (parts, tags, style, whole))
    every = {NOTES, "notes_parts=2", TAGS, "notes_tag_style=long"}
    assert view.batch_options().extension_options == every
    whole.setChecked(True)
    view._refresh()
    # The excluded box and both lists are disabled; the notes box itself is not.
    assert box.isEnabled() and whole.isEnabled()
    assert not tags.isEnabled() and not style.isEnabled() and not parts.isEnabled()
    assert tags.isChecked() and style.currentData() == "long" and parts.currentData() == "2"
    assert view.batch_options().extension_options == {NOTES, WHOLE}
    summary = view.choices_summary.text()
    assert "notes added, labelled as a whole" in summary
    assert "tags added" not in summary and "2 parts" not in summary
    # Settings keep the excluded box and the lists as the user left them.
    assert view._save_settings()
    assert view.settings["extension_options"] == sorted(every | {WHOLE})
    whole.setChecked(False)
    view._refresh()
    assert all(widget.isEnabled() for widget in (parts, tags, style))
    assert view.batch_options().extension_options == every
    # An excluding option that cannot be on excludes nothing.
    unsupported = with_whole(with_tags(notes(Behaviour())), supported=False)
    other = window(qtbot, tmp_path / "b", unsupported, installed=(MODEL,))
    for key in (NOTES, TAGS, WHOLE):
        other.extension_boxes[key].setChecked(True)
    other._refresh()
    assert other.extension_boxes[TAGS].isEnabled() and other.extension_choices[NOTES].isEnabled()
    assert other.batch_options().extension_options == {NOTES, TAGS}


def test_a_saved_queue_drops_what_a_kept_option_excludes(tmp_path) -> None:
    state = tmp_path / "queue.json"

    def saved_and_loaded(held: set[str], found: extensions.Extensions) -> frozenset[str]:
        options = BatchOptions("tiny", tmp_path / "out", extension_options=frozenset(held))
        with extensions.use(with_whole(with_tags(notes(Behaviour())))):
            save_batch(state, options, [Job(tmp_path / "a.wav")])
        with extensions.use(found):
            loaded = load_batch(state)
        assert loaded is not None
        return loaded[0].extension_options

    kept = {NOTES, "notes_parts=2", TAGS, "notes_tag_style=long"}
    assert saved_and_loaded(kept | {WHOLE}, with_whole(with_tags(notes(Behaviour())))) == {
        NOTES,
        WHOLE,
    }
    assert saved_and_loaded(kept, with_whole(with_tags(notes(Behaviour())))) == kept
    # Without notes nothing that needs it stays, so the whole option excludes nothing.
    assert (
        saved_and_loaded((kept | {WHOLE}) - {NOTES}, with_whole(with_tags(notes(Behaviour()))))
        == frozenset()
    )
    unsupported = with_whole(with_tags(notes(Behaviour())), supported=False)
    assert saved_and_loaded(kept | {WHOLE}, unsupported) == kept


def test_a_stage_of_an_excluded_option_never_runs(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    behaviour = Behaviour()
    found = with_whole(with_tags(notes(behaviour), behaviour))
    job = run(tmp_path, paths, behaviour, found=found, held={TAGS, WHOLE})
    assert job.status == JobStatus.DONE
    # Only the notes step ran; it has the model, the tags step none.
    assert [given.model is not None for given in behaviour.seen] == [True]
    job = run(tmp_path, paths, behaviour, out="b", found=found, held={TAGS})
    assert [given.model is not None for given in behaviour.seen] == [True, True, False]


def test_options_exclude_only_while_held() -> None:
    found = with_whole(with_tags(notes(Behaviour())))
    assert found.excluded({NOTES, TAGS}) == frozenset()
    assert found.excluded({NOTES, WHOLE}) == {TAGS, PARTS.key}
    assert extensions.Extensions().excluded({WHOLE}) == frozenset()


@pytest.mark.parametrize("stuck", ["each other", "itself", "its required option"])
def test_options_that_would_leave_a_box_stuck_are_refused(stuck) -> None:
    """A box disabled while checked could not be turned off: such options are an error
    of the extension, refused where its options are used."""
    found = with_whole(with_tags(notes(Behaviour())))
    tags, whole = found.option(TAGS), found.option(WHOLE)
    assert tags is not None and whole is not None
    if stuck == "each other":
        found.options[found.options.index(tags)] = replace(tags, excludes=(WHOLE,))
    else:
        key = WHOLE if stuck == "itself" else NOTES
        found.options[found.options.index(whole)] = replace(whole, excludes=(key,))
    with pytest.raises(ValueError, match="exclude each other"), extensions.use(found):
        pass
    # Excluding the required option's list, as the whole option does, is allowed.
    with extensions.use(with_whole(with_tags(notes(Behaviour())))):
        pass


# Fixed wording for failure reasons.
NEEDS_MEMORY = "Done, without notes: not enough free {memory}"


def with_messages(found: extensions.Extensions) -> extensions.Extensions:
    found.stages[0] = replace(found.stages[0], messages=(("notes_memory", NEEDS_MEMORY),))
    return found


def test_a_failed_stage_shows_the_fixed_text_registered_for_its_reason(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
    caplog,
    monkeypatch,
) -> None:
    import logging

    monkeypatch.setattr(logging.getLogger("dusty"), "propagate", True)
    behaviour = Behaviour()
    behaviour.mode, behaviour.reason = "fail", "notes_memory"
    with caplog.at_level("INFO", logger="dusty"):
        job = run(tmp_path, paths, behaviour, found=with_messages(notes(behaviour)))
    # Shown exactly as registered, never formatted, and the file is still saved.
    assert job.status == JobStatus.DONE and job.stage_failed == NEEDS_MEMORY
    assert "Part" not in outputs(job)["txt"].decode()
    assert "stage_failed" in caplog.text and "=notes reason=notes_memory" in caplog.text
    assert NEEDS_MEMORY not in caplog.text
    behaviour.reason = "notes exit 5"
    job = run(tmp_path, paths, behaviour, out="b", found=with_messages(notes(behaviour)))
    assert job.stage_failed == "Done, without notes"


def test_a_failure_reason_never_reaches_the_list_as_text(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    """Only a registered text, chosen by its reason, or the step's own text is shown."""
    behaviour = Behaviour()
    behaviour.mode = "fail"
    for index, reason in enumerate(
        (str(tmp_path / "private talk.wav"), "notes_memory 3 GB", "{memory}", "")
    ):
        behaviour.reason = reason
        job = run(
            tmp_path, paths, behaviour, out=f"o{index}", found=with_messages(notes(behaviour))
        )
        assert job.stage_failed == "Done, without notes"
    failing = with_messages(notes(behaviour)).stages[0]
    assert extensions.failed_text(failing, "notes_memory") == NEEDS_MEMORY
    assert extensions.failed_text(failing, "NOTES_MEMORY") == "Done, without notes"


def test_without_exclusions_or_messages_options_and_failures_are_as_before(
    qtbot,
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    """Both additions are inert unless an extension uses them."""
    found = with_tags(notes(Behaviour()))
    assert all(option.excludes == () for option in found.options)
    assert all(step.messages == () for step in found.stages)
    view = window(qtbot, tmp_path, found, installed=(MODEL,))
    for notes_on, tags_on in ((False, False), (False, True), (True, False), (True, True)):
        view.extension_boxes[NOTES].setChecked(notes_on)
        view.extension_boxes[TAGS].setChecked(tags_on)
        view._refresh()
        assert view.extension_boxes[NOTES].isEnabled()
        assert view.extension_boxes[TAGS].isEnabled() is notes_on
        held = {NOTES} if notes_on else set()
        assert view.batch_options().extension_options == held | (
            {TAGS} if notes_on and tags_on else set()
        )
    behaviour = Behaviour()
    behaviour.mode = "fail"
    for index, reason in enumerate(("notes exit 5", "notes_memory", "")):
        behaviour.reason = reason
        job = run(tmp_path, paths, behaviour, out=f"o{index}")
        assert job.stage_failed == "Done, without notes"


# The engine slot (ADR 0040, amendment 2026-11-17) with a stand-in engine. "Echo" is a
# made up extension engine: while its option is on it transcribes a job instead of
# Whisper. Whisper's own path is checked to be unchanged without it, and to take over
# whenever the engine cannot run or fails. No real engine is involved.

ECHO = "echo"
ECHO_FAILED = "Done with the default engine"
ECHO_TEXT = " Echo heard this."


class Echo:
    """The stand-in engine: ``mode`` is "ok", "fail", "crash" or "cancel"; ``ran_on`` is
    the backend its transcript reports."""

    def __init__(self, mode: str = "ok", ran_on: str = "cpu") -> None:
        self.mode = mode
        self.ran_on = ran_on
        self.seen: list[extensions.EngineInput] = []

    def __call__(self, given: extensions.EngineInput) -> Transcript:
        self.seen.append(given)
        given.on_progress(0.5)
        # A work file of the engine's own, recorded so it is removed with the job's.
        (given.work / "echo-pass-0000.wav").write_bytes(b"RIFF pass")
        given.record("echo-pass-0000.wav")
        if self.mode == "fail":
            raise extensions.StageFailed("echo exit 3")
        if self.mode == "cancel":
            raise extensions.StageFailed("cancelled", cancelled=True)
        if self.mode == "crash":
            raise RuntimeError("Echo could not read /Users/private/recording.wav")
        heard = Word(ECHO_TEXT, 1.0, 0.0, 1.5)
        return Transcript(
            segments=(Segment(0, 0.0, 1.5, ECHO_TEXT, (heard,)),),
            language="en",
            task="transcribe",
            model_id="echo-model",
            backend=self.ran_on,  # type: ignore[arg-type]
            duration_sec=11.0,
        )


def echo_extension(engine: Echo, *, supported: bool = True) -> extensions.Extensions:
    found = extensions.Extensions()
    found.options.append(
        extensions.Option(
            key=ECHO,
            row="Engine",
            label="Transcribe with Echo (English only)",
            help="A stand-in engine.",
            summary="Echo",
            unsupported="Not on this computer.",
            supported=lambda: supported,
            model=MODEL,
            model_missing="Download Echo first.",
        )
    )
    found.engines.append(extensions.Engine(ECHO, True, ECHO_FAILED, engine))
    found.models.append(
        extensions.ExtraModel(MODEL, "notes-models.json", "Echo", "For Echo", "English", "Echo")
    )
    return found


def run_echo(
    tmp_path,
    paths,  # noqa: F811
    found,
    *,
    on=True,
    task="transcribe",
    model="installed",
    out="out",
    backend="cpu",
):
    source = tmp_path / "in" / "talk.wav"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"RIFF public fixture stand-in")
    options = BatchOptions(
        "tiny",
        tmp_path / out,
        formats=("txt", "srt", "vtt", "json"),
        backend=backend,
        task=task,
        extension_options=frozenset({ECHO}) if on else frozenset(),
    )
    job = Job(source)
    with extensions.use(found):
        Coordinator(paths, Registry(tmp_path / "models", model)).run_batch(
            [job], options, cancel=threading.Event()
        )
    return job


def echo_outputs(job: Job) -> dict[str, object]:
    """Each output; JSON without its creation time, which differs between runs."""
    found: dict[str, object] = {}
    for path in job.outputs:
        if path.suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            data.pop("created_utc")
            found["json"] = data
        else:
            found[path.suffix[1:]] = path.read_bytes()
    return found


def leftover_work(paths) -> list[Path]:  # noqa: F811
    work = paths.user_dir / "work"
    return [p for p in work.rglob("*") if p.is_file()] if work.exists() else []


def test_the_engine_transcribes_instead_of_whisper(tmp_path, paths, native) -> None:  # noqa: F811
    engine = Echo()
    job = run_echo(tmp_path, paths, echo_extension(engine))
    assert job.status == JobStatus.DONE and job.stage_failed is None
    assert "whisper" not in native.calls
    txt = echo_outputs(job)["txt"]
    assert isinstance(txt, bytes) and txt.decode("utf-8").strip() == ECHO_TEXT.strip()
    (given,) = engine.seen
    assert given.model == tmp_path / "models" / "dusty-notes.onnx"
    assert given.vad_model.name == Registry(tmp_path).vad_path().name
    assert given.gpu is False and given.threads >= 1 and given.duration_sec == 11.0
    assert given.wav.name == "audio.wav" and given.work == given.wav.parent
    assert job.backend_used == "cpu"
    # The engine's recorded work file went with the job's other work files.
    assert leftover_work(paths) == []


def test_a_failed_engine_leaves_the_job_to_whisper(tmp_path, paths, native) -> None:  # noqa: F811
    failing = run_echo(tmp_path, paths, echo_extension(Echo("fail")), out="a")
    assert failing.status == JobStatus.DONE and failing.stage_failed == ECHO_FAILED
    assert native.calls.count("whisper") == 1
    plain = run_echo(tmp_path, paths, extensions.Extensions(), on=False, out="b")
    assert echo_outputs(failing) == echo_outputs(plain)
    assert leftover_work(paths) == []


def test_a_cancelled_engine_cancels_the_job(tmp_path, paths, native) -> None:  # noqa: F811
    job = run_echo(tmp_path, paths, echo_extension(Echo("cancel")))
    assert job.status == JobStatus.CANCELLED and job.outputs == []
    assert "whisper" not in native.calls


@pytest.mark.parametrize("model", ["missing", "corrupt"])
def test_a_missing_or_damaged_model_leaves_the_job_to_whisper(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
    model,
) -> None:
    engine = Echo()
    job = run_echo(tmp_path, paths, echo_extension(engine), model=model)
    assert job.status == JobStatus.DONE and job.stage_failed == ECHO_FAILED
    assert engine.seen == [] and native.calls.count("whisper") == 1


def test_a_translation_always_goes_to_whisper(tmp_path, paths, native) -> None:  # noqa: F811
    engine = Echo()
    job = run_echo(tmp_path, paths, echo_extension(engine), task="translate")
    assert engine.seen == [] and native.calls.count("whisper") == 1
    assert job.status == JobStatus.DONE and job.stage_failed is None


def test_an_unsupported_engine_never_runs_even_from_a_restored_queue(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    engine = Echo()
    job = run_echo(tmp_path, paths, echo_extension(engine, supported=False))
    assert engine.seen == [] and native.calls.count("whisper") == 1
    assert job.status == JobStatus.DONE


def test_without_an_engine_whisper_writes_exactly_what_it_wrote(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
) -> None:
    """No add-on at all, and an engine registered with its option off: the same files."""
    engine = Echo()
    off = run_echo(tmp_path, paths, echo_extension(engine), on=False, out="a")
    none = run_echo(tmp_path, paths, extensions.Extensions(), on=False, out="b")
    assert engine.seen == [] and native.calls.count("whisper") == 2
    assert echo_outputs(off) == echo_outputs(none) and off.stage_failed is None is none.stage_failed


def test_with_no_extensions_no_engine_is_chosen(tmp_path, paths) -> None:  # noqa: F811
    options = BatchOptions("tiny", tmp_path, extension_options=frozenset({ECHO}))
    with extensions.use(extensions.Extensions()):
        coordinator = Coordinator(paths, Registry(tmp_path / "models"))
        assert coordinator._engine(Job(tmp_path / "a.wav"), options) is None


def test_an_english_only_engine_fixes_the_language_and_takes_no_prompt(qtbot, tmp_path) -> None:
    view = window(qtbot, tmp_path, echo_extension(Echo()), installed=(MODEL,))
    view._set_combo(view.language_choice, "fr")
    view._rules()
    assert view.language_choice.isEnabled() and view.prompt.isEnabled()
    view.extension_boxes[ECHO].setChecked(True)
    assert view.language_choice.currentData() == "en"
    assert not view.language_choice.isEnabled() and not view.prompt.isEnabled()
    translate = view.task_choice.model().item(1)
    assert translate is not None and not translate.isEnabled()
    assert view.batch_options().language == "en"
    view.extension_boxes[ECHO].setChecked(False)
    assert view.language_choice.currentData() == "fr"
    assert view.language_choice.isEnabled() and view.prompt.isEnabled()


def test_any_engine_error_leaves_the_job_to_whisper_and_logs_a_fixed_code_only(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
    caplog,
    monkeypatch,
) -> None:
    import logging

    # Another test may have configured Dusty's file log, which stops propagation.
    monkeypatch.setattr(logging.getLogger("dusty"), "propagate", True)
    with caplog.at_level("INFO", logger="dusty"):
        job = run_echo(tmp_path, paths, echo_extension(Echo("crash")))
    assert job.status == JobStatus.DONE and job.stage_failed == ECHO_FAILED
    assert native.calls.count("whisper") == 1
    assert "engine_failed engine=echo reason=unexpected" in caplog.text
    assert "RuntimeError" not in caplog.text
    assert "private" not in caplog.text and "recording" not in caplog.text


@pytest.mark.parametrize(("ran_on", "fell_back"), [("metal", False), ("cpu", True)])
def test_the_job_records_where_the_engine_ran(
    tmp_path,
    paths,  # noqa: F811
    native,  # noqa: F811
    ran_on,
    fell_back,
) -> None:
    """A graphics card job the engine finished on the processor is marked as a Whisper
    GPU fallback is; one it finished on the card is not."""
    engine = Echo(ran_on=ran_on)
    job = run_echo(tmp_path, paths, echo_extension(engine), backend="metal")
    assert engine.seen[0].gpu is True
    assert job.backend_used == ran_on and job.gpu_fallback is fell_back
    assert "whisper" not in native.calls

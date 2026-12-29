"""The window shows each file's language and can transcribe one file again in another (ADR 0049)."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog

from dusty.app import messages as M
from dusty.app.table import QueueModel
from dusty.app.window import MainWindow
from dusty.app.workers import Prepared
from dusty.core import Job, JobStatus
from dusty.runtime_paths import RuntimePaths, resolve_paths

REPO = Path(__file__).resolve().parents[2]
LANGUAGE = M.HEADERS.index("Language")
STATUS_COLUMN = M.HEADERS.index("Status")


@pytest.fixture
def window(qtbot, tmp_path: Path):
    dev = resolve_paths(repo_root=REPO, frozen=False)
    places = RuntimePaths(dev.bin_dir, dev.models_dir, dev.resources_dir, tmp_path / "user")
    view = MainWindow(places, interactive=False)
    qtbot.addWidget(view)
    view.apply_prepared(
        Prepared(
            tuple(view.registry.manifest.models),
            False,
            {"schema_version": 1, "welcome_seen": True},
            vad_installed=True,
        )
    )
    view.output_dir = tmp_path / "out"
    view.show()
    view._refresh()
    return view


def _shown(model: QueueModel, column: int, row: int = 0) -> str:
    return model.data(model.index(row, column), Qt.ItemDataRole.DisplayRole)


def test_a_finished_file_shows_its_language_by_name(qtbot) -> None:
    model = QueueModel()
    done = Job(Path("a.wav"), status=JobStatus.DONE, detected_language="nn")
    running = Job(Path("b.wav"), status=JobStatus.TRANSCRIBING, detected_language="fr")
    model.set_jobs([done, running])
    assert _shown(model, LANGUAGE, 0) == "Nynorsk"
    assert _shown(model, LANGUAGE, 1) == M.EMPTY_CELL
    assert M.language_name("zz") == "zz" and M.language_name(None) == M.EMPTY_CELL


def test_the_status_says_plainly_that_the_language_is_being_found(qtbot) -> None:
    model = QueueModel()
    job = Job(Path("a.wav"), status=JobStatus.TRANSCRIBING, finding_language=True)
    model.set_jobs([job])
    assert _shown(model, STATUS_COLUMN) == M.FINDING_LANGUAGE
    job.finding_language = False
    assert _shown(model, STATUS_COLUMN) != M.FINDING_LANGUAGE


def _finished(window: MainWindow, tmp_path: Path) -> Job:
    source = tmp_path / "a.wav"
    source.write_bytes(b"RIFF stand-in")
    job = Job(source, status=JobStatus.DONE, detected_language="nn")
    window.model.set_jobs([job])
    window.table.selectRow(0)
    return job


def test_one_click_runs_that_file_alone_again_in_the_chosen_language(
    window, tmp_path, monkeypatch
) -> None:
    window._set_combo(window.model_choice, "small")
    job = _finished(window, tmp_path)
    other = Job(tmp_path / "b.wav", status=JobStatus.DONE)
    window.model.set_jobs([job, other])
    window.table.selectRow(0)
    started = []
    monkeypatch.setattr(window, "start_batch", lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (M.language_name("en"), True))
    assert window._run_again_job() is job
    window.run_again(job)
    assert started == [{"only": job.id}]
    assert job.language == "en" and job.status == JobStatus.QUEUED
    assert other.status == JobStatus.DONE and other.language is None


def test_closing_the_choice_changes_nothing(window, tmp_path, monkeypatch) -> None:
    window._set_combo(window.model_choice, "small")
    job = _finished(window, tmp_path)
    started = []
    monkeypatch.setattr(window, "start_batch", lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: ("", False))
    window.run_again(job)
    assert started == [] and job.status == JobStatus.DONE and job.language is None


def test_the_choice_lists_every_language_but_auto_detect(window) -> None:
    codes = window._language_codes()
    assert "auto" not in codes and len(codes) == len(M.LANGUAGES)


def test_no_run_again_for_an_english_only_model_or_an_unfinished_file(window, tmp_path) -> None:
    job = _finished(window, tmp_path)
    window._set_combo(window.model_choice, "small.en")
    assert window._run_again_job() is None
    window._set_combo(window.model_choice, "small")
    assert window._run_again_job() is job
    job.status = JobStatus.CANCELLED
    assert window._run_again_job() is None


class _Signal:
    def connect(self, slot) -> None:
        pass


class _Worker:
    made: list = []

    def __init__(self, places, registry, jobs, options, vulkan_ok):
        _Worker.made.append((jobs, options))
        self.changed = self.collision = self.failed = _Signal()
        self.state_failed = self.finished = _Signal()

    def start(self) -> None:
        pass


def _stopped(window: MainWindow) -> None:
    """The stand-in never finishes; without this, closing the window would ask."""
    window.running = False
    window.batch = None


@pytest.mark.parametrize(
    ("chosen", "used"),
    [("skip", "ask"), ("ask", "ask"), ("overwrite", "overwrite"), ("keep_both", "keep_both")],
)
def test_a_run_again_asks_where_the_setting_would_skip(
    window, tmp_path, monkeypatch, chosen, used
) -> None:
    from dataclasses import replace

    window._set_combo(window.model_choice, "small")
    job = _finished(window, tmp_path)
    other = Job(tmp_path / "b.wav", status=JobStatus.DONE)
    window.model.set_jobs([job, other])
    window.table.selectRow(0)
    plain = window.batch_options()
    monkeypatch.setattr(window, "batch_options", lambda: replace(plain, collision=chosen))
    monkeypatch.setattr("dusty.app.window.is_synced", lambda path: False)
    monkeypatch.setattr("dusty.app.window.BatchWorker", _Worker)
    _Worker.made.clear()
    window.run_again(job, "en")
    ((jobs, options),) = _Worker.made
    assert [item.id for item in jobs] == [job.id] and options.collision == used
    _stopped(window)


@pytest.mark.parametrize("chosen", ["skip", "ask", "overwrite", "keep_both"])
def test_an_ordinary_start_keeps_the_setting(window, tmp_path, monkeypatch, chosen) -> None:
    from dataclasses import replace

    source = tmp_path / "a.wav"
    source.write_bytes(b"RIFF stand-in")
    window.model.set_jobs([Job(source)])
    window._refresh()
    plain = window.batch_options()
    monkeypatch.setattr(window, "batch_options", lambda: replace(plain, collision=chosen))
    monkeypatch.setattr("dusty.app.window.is_synced", lambda path: False)
    monkeypatch.setattr("dusty.app.window.BatchWorker", _Worker)
    _Worker.made.clear()
    window.start_batch()
    ((_jobs, options),) = _Worker.made
    assert options.collision == chosen
    _stopped(window)

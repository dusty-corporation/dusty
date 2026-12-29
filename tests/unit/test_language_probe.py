"""The language probe before transcription (ADR 0049), with fake processes.

The process runner is replaced at the shims in dusty.engine.ffmpeg and dusty.engine.whisper,
so the coordinator, the probe's arguments, the piece it writes and the transcription's arguments
are the real code. No recognised text is involved.
"""

import json
import threading
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from dusty.app import messages as M
from dusty.core import BatchOptions, Job, JobStatus
from dusty.core.languages import LANGUAGE_CODES
from dusty.engine import binaries, ffmpeg, whisper
from dusty.engine import language as probe
from dusty.models import ModelCorrupt, ModelMissing
from dusty.queue import Coordinator
from dusty.queue.storage import load_batch, save_batch
from dusty.runtime_paths import RuntimePaths

REPO = Path(__file__).resolve().parents[2]
LOW_RATE = 100  # a low sample rate keeps the made-up decoded audio small
DETECTED = "whisper_full_with_state: auto-detected language: {} (p = 0.912345)"


def _silent_wav(path: Path, seconds: float, rate: int = LOW_RATE) -> None:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\0\0" * int(seconds * rate))


def _seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as reader:
        return reader.getnframes() / reader.getframerate()


class FakeProcesses:
    """ffprobe, ffmpeg and the engine program without processes; the probe answers as told."""

    def __init__(self, seconds: float, probe: dict | None = None):
        self.seconds = seconds
        self.probe = probe if probe is not None else {"lines": [DETECTED.format("fr")]}
        self.probes: list[list[str]] = []
        self.runs: list[list[str]] = []
        self.piece_seconds: list[float] = []

    def run_ffmpeg(self, args, **kwargs):
        if Path(args[0]).name.startswith("ffprobe"):
            kwargs["on_stdout"](
                json.dumps({"streams": [{"codec_type": "audio", "duration": str(self.seconds)}]})
            )
        else:
            _silent_wav(Path(args[-1]), self.seconds)
        return SimpleNamespace(cancelled=False, exit_code=0, elapsed_sec=0.01)

    def run_whisper(self, args, **kwargs):
        cancel = kwargs.get("cancel")
        if "-dl" in args:
            self.probes.append(list(args))
            self.piece_seconds.append(_seconds(Path(args[args.index("-f") + 1])))
            if "raise" in self.probe:
                raise self.probe["raise"]
            for line in self.probe.get("lines", ()):
                kwargs["on_stderr"](line)
            if self.probe.get("set_cancel"):
                self.probe["set_cancel"].set()
            return SimpleNamespace(
                cancelled=self.probe.get("cancelled", False),
                exit_code=self.probe.get("exit_code", 0),
                elapsed_sec=0.2,
            )
        self.runs.append(list(args))
        if cancel is not None and cancel.is_set():
            return SimpleNamespace(cancelled=True, exit_code=1, elapsed_sec=0.0)
        language = args[args.index("-l") + 1]
        stem = args[args.index("-of") + 1]
        Path(stem + ".json").write_text(
            json.dumps(
                {
                    "result": {"language": "en" if language == "auto" else language},
                    "transcription": [
                        {"offsets": {"from": 0, "to": 1000}, "text": " ab", "tokens": []}
                    ],
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(cancelled=False, exit_code=0, elapsed_sec=0.5)

    @property
    def run_language(self) -> str:
        return self.runs[-1][self.runs[-1].index("-l") + 1]


class StubRegistry:
    def __init__(self, folder: Path):
        self.folder = folder
        self.manifest = SimpleNamespace(
            models={
                "tiny": SimpleNamespace(english_only=False, supports_translate=True),
                "tiny.en": SimpleNamespace(english_only=True, supports_translate=False),
            }
        )

    def model_path(self, model_id: str) -> Path:
        return self.folder / f"ggml-{model_id}.bin"

    def vad_path(self) -> Path:
        return self.folder / "ggml-silero-vad.bin"


@pytest.fixture
def fakes(monkeypatch):
    def install(seconds: float = 900.0, probe: dict | None = None) -> FakeProcesses:
        fake = FakeProcesses(seconds, probe)
        monkeypatch.setattr(ffmpeg, "run_job_process", fake.run_ffmpeg)
        monkeypatch.setattr(whisper, "run_job_process", fake.run_whisper)
        return fake

    return install


def _run(tmp_path: Path, job: Job | None = None, *, cancel=None, on_change=None, **choices):
    places = RuntimePaths(
        tmp_path / "bin", tmp_path / "models", REPO / "resources", tmp_path / "user"
    )
    source = tmp_path / "input/meeting.wav"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"RIFF stand-in")
    job = job or Job(source)
    options = BatchOptions(
        choices.pop("model_id", "tiny"),
        tmp_path / "out",
        formats=("json",),
        backend="cpu",
        **choices,
    )
    Coordinator(places, StubRegistry(places.models_dir)).run_batch(
        [job], options, vulkan_ok=False, cancel=cancel, on_change=on_change
    )
    return job


# When it runs


@pytest.mark.parametrize("task", ["transcribe", "translate"])
def test_the_run_uses_the_language_found_at_the_first_speech(tmp_path, fakes, task) -> None:
    fake = fakes()
    job = _run(tmp_path, task=task)
    assert job.status == JobStatus.DONE
    assert len(fake.probes) == 1 and fake.run_language == "fr"
    assert job.detected_language == "fr"
    args = fake.probes[0]
    assert args[args.index("-l") + 1] == "auto"
    assert {"-dl", "--vad", "-vm", "-ng"} <= set(args)
    # The engine's JSON is not read: with no speech it still names English.
    assert "-ojf" not in args and "-np" not in args
    # Only the first ten minutes of the decoded audio are given to the probe.
    assert fake.piece_seconds == [probe.PIECE_SEC]
    assert ("-tr" in fake.runs[0]) == (task == "translate")


def test_the_probe_leaves_nothing_in_the_work_area(tmp_path, fakes) -> None:
    fake = fakes()
    job = _run(tmp_path)
    assert job.status == JobStatus.DONE and len(fake.probes) == 1
    assert list((tmp_path / "user/work").iterdir()) == []


def test_a_file_shorter_than_the_piece_is_probed_whole(tmp_path, fakes) -> None:
    fake = fakes(seconds=95.0)
    _run(tmp_path)
    assert fake.piece_seconds == [95.0]


@pytest.mark.parametrize(
    "choices",
    [
        {"language": "de"},
        {"vad": True},
        {"model_id": "tiny.en", "language": "en"},
        {"model_id": "tiny.en"},
    ],
    ids=["language-chosen", "skip-long-silences", "english-only", "english-only-auto"],
)
def test_no_probe_where_the_engine_already_knows_or_hears_speech(tmp_path, fakes, choices) -> None:
    fake = fakes()
    job = _run(tmp_path, **choices)
    assert job.status == JobStatus.DONE and fake.probes == []


@pytest.mark.parametrize("seconds", [12.0, probe.SHORTEST_PROBED_SEC])
def test_a_file_of_thirty_seconds_or_less_is_not_probed(tmp_path, fakes, seconds) -> None:
    fake = fakes(seconds=seconds)
    _run(tmp_path)
    assert fake.probes == [] and fake.run_language == "auto"


# It never fails a file


@pytest.mark.parametrize(
    "answer",
    [
        {"lines": [], "exit_code": 0},  # no speech in the piece: the engine detected nothing
        {"lines": [DETECTED.format("fr")], "exit_code": 1},
        {"lines": [DETECTED.format("fr")], "cancelled": True},
        {"lines": [DETECTED.format("xx")]},  # a code Dusty does not offer
        {"lines": [DETECTED.format("fr"), DETECTED.format("de")]},
        {"raise": OSError("cannot start")},
        {"raise": ValueError("Executable is not approved")},
    ],
    ids=[
        "silent",
        "failed",
        "stopped-by-time-limit",
        "unknown-code",
        "two-answers",
        "cannot-start",
        "not-approved",
    ],
)
def test_any_probe_failure_runs_the_file_as_before(tmp_path, fakes, answer) -> None:
    fake = fakes(probe=answer)
    job = _run(tmp_path)
    assert len(fake.probes) == 1
    assert job.status == JobStatus.DONE and fake.run_language == "auto"
    assert job.detected_language == "en" and not job.finding_language


def test_an_unreadable_decoded_file_is_not_probed_and_still_runs(
    tmp_path, fakes, monkeypatch
) -> None:
    fake = fakes()

    def broken(args, **kwargs):
        result = fake.run_ffmpeg(args, **kwargs)
        if not Path(args[0]).name.startswith("ffprobe"):
            Path(args[-1]).write_bytes(b"RIFF not a wave file")
        return result

    monkeypatch.setattr(ffmpeg, "run_job_process", broken)
    job = _run(tmp_path)
    assert fake.probes == [] and job.status == JobStatus.DONE


def test_a_cancel_during_the_probe_stops_the_file(tmp_path, fakes) -> None:
    stop = threading.Event()
    fake = fakes(probe={"lines": [DETECTED.format("fr")], "set_cancel": stop})
    job = _run(tmp_path, cancel=stop)
    assert job.status == JobStatus.CANCELLED
    assert all(args[args.index("-l") + 1] == "auto" for args in fake.runs)


def test_the_window_is_told_while_the_language_is_found(tmp_path, fakes) -> None:
    fakes()
    seen = []
    _run(tmp_path, on_change=lambda job: seen.append((job.status, job.finding_language)))
    assert (JobStatus.TRANSCRIBING, True) in seen
    assert seen[-1] == (JobStatus.DONE, False)


# Running one file again in a chosen language


def test_a_language_chosen_for_one_file_is_used_without_a_probe(tmp_path, fakes) -> None:
    fake = fakes()
    job = Job(tmp_path / "input/meeting.wav", language="es")
    _run(tmp_path, job)
    assert fake.probes == [] and fake.run_language == "es"
    assert job.detected_language == "es"


def test_an_english_only_model_keeps_english_for_a_chosen_language(tmp_path, fakes) -> None:
    fake = fakes()
    job = Job(tmp_path / "input/meeting.wav", language="es")
    _run(tmp_path, job, model_id="tiny.en", language="en")
    assert fake.run_language == "en"


def test_the_queue_keeps_a_chosen_language_and_drops_an_unknown_one(tmp_path) -> None:
    state = tmp_path / "queue.json"
    options = BatchOptions("tiny", tmp_path / "out")
    jobs = [Job(tmp_path / "a.wav", language="fa"), Job(tmp_path / "b.wav")]
    save_batch(state, options, jobs)
    loaded = load_batch(state)
    assert loaded is not None and [job.language for job in loaded[1]] == ["fa", None]
    data = json.loads(state.read_text(encoding="utf-8"))
    # A file without a chosen language is saved as before, with no key for it.
    assert "language" not in data["jobs"][1]
    data["jobs"][0]["language"] = "xx"
    state.write_text(json.dumps(data), encoding="utf-8")
    loaded = load_batch(state)
    assert loaded is not None and [job.language for job in loaded[1]] == [None, None]


# The pieces


def test_a_piece_is_cut_from_a_start_and_is_empty_past_the_end(tmp_path) -> None:
    audio = tmp_path / "audio.wav"
    _silent_wav(audio, 1300.0)
    piece = tmp_path / "piece.wav"
    assert probe.write_piece(audio, piece, start_sec=1200.0) and _seconds(piece) == 100.0
    assert probe.write_piece(audio, piece) and _seconds(piece) == probe.PIECE_SEC
    assert not probe.write_piece(audio, tmp_path / "none.wav", start_sec=1300.0)
    (tmp_path / "bad.wav").write_bytes(b"not audio")
    assert not probe.write_piece(tmp_path / "bad.wav", tmp_path / "out.wav")


def test_the_probe_offers_only_languages_the_window_names() -> None:
    assert {code for code, _name in M.LANGUAGES} == LANGUAGE_CODES


# Without the voice detection model


@pytest.mark.parametrize("error", [ModelMissing, ModelCorrupt, OSError])
def test_without_the_voice_detector_the_language_is_found_as_before(
    tmp_path, fakes, monkeypatch, error
) -> None:
    def refused(self):
        raise error("voice detection model")

    monkeypatch.setattr(StubRegistry, "vad_path", refused)
    fake = fakes()
    job = _run(tmp_path)
    assert job.status == JobStatus.DONE
    assert fake.probes == [] and fake.run_language == "auto"


# The graphics checks of a transcription apply to the probe


METAL_LINES = (REPO / "tests/fixtures/engine/mac-metal-full-stderr.txt").read_text().splitlines()
METAL_FAILURE = "ggml_metal_synchronize: error: command buffer 0 failed with status 5"


def _probe_metal(lines: list[str]) -> str | None:
    def engine(args, **kwargs):
        for line in lines:
            kwargs["on_stderr"](line)
        return SimpleNamespace(cancelled=False, exit_code=0, elapsed_sec=0.2)

    return probe.probe_language(
        Path("engine"),
        Path("model.bin"),
        Path("vad.bin"),
        Path("piece.wav"),
        threads=4,
        backend="metal",
        runner=engine,
    )


def test_a_metal_probe_is_held_to_the_runs_checks() -> None:
    found = DETECTED.format("fr")
    assert _probe_metal([*METAL_LINES, found]) == "fr"
    # A failed Metal command beside a language line: the language is not used.
    assert _probe_metal([*METAL_LINES, found, METAL_FAILURE]) is None
    # Nothing shows that Metal was selected: the wrong backend.
    assert _probe_metal([found]) is None


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(binaries, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("dusty.platform.virtual_mac.is_virtual_mac", lambda: False)


def _fallback(tmp_path, monkeypatch, second: dict, cancel=None):
    """A Metal probe answers French, the Metal transcription fails on the GPU, then the
    processor takes over."""
    fake = FakeProcesses(900.0)
    probes = iter([{"lines": [*METAL_LINES, DETECTED.format("fr")]}, second])
    metal_failed = []

    def engine(args, **kwargs):
        if "-dl" in args:
            fake.probe = next(probes)
            return fake.run_whisper(args, **kwargs)
        if "-ng" not in args and not metal_failed:
            metal_failed.append(True)
            for line in [*METAL_LINES, METAL_FAILURE]:
                kwargs["on_stderr"](line)
            return SimpleNamespace(cancelled=False, exit_code=1, elapsed_sec=0.1)
        return fake.run_whisper(args, **kwargs)

    monkeypatch.setattr(ffmpeg, "run_job_process", fake.run_ffmpeg)
    monkeypatch.setattr(whisper, "run_job_process", engine)
    places = RuntimePaths(
        tmp_path / "bin", tmp_path / "models", REPO / "resources", tmp_path / "user"
    )
    source = tmp_path / "input/meeting.wav"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"RIFF stand-in")
    job = Job(source)
    options = BatchOptions("tiny", tmp_path / "out", formats=("json",), backend="auto")
    Coordinator(places, StubRegistry(places.models_dir)).run_batch(
        [job], options, vulkan_ok=True, cancel=cancel
    )
    return job, fake


def test_a_run_that_falls_back_finds_the_language_again_on_the_processor(
    tmp_path, monkeypatch, mac
) -> None:
    job, fake = _fallback(tmp_path, monkeypatch, {"lines": [DETECTED.format("de")]})
    assert job.status == JobStatus.DONE and job.gpu_fallback
    assert [("-ng" in args) for args in fake.probes] == [False, True]
    assert fake.run_language == "de" and job.detected_language == "de"
    # The piece is written and recorded twice with the same bytes; the work area is
    # still cleaned, so the decoded audio is not left behind.
    assert list((tmp_path / "user/work").iterdir()) == []


def test_a_second_probe_that_finds_nothing_runs_on_automatic(tmp_path, monkeypatch, mac) -> None:
    job, fake = _fallback(tmp_path, monkeypatch, {"lines": []})
    assert job.status == JobStatus.DONE and fake.run_language == "auto"


def test_a_cancel_in_the_second_probe_cancels_the_file(tmp_path, monkeypatch, mac) -> None:
    stop = threading.Event()
    job, fake = _fallback(
        tmp_path, monkeypatch, {"lines": [DETECTED.format("de")], "set_cancel": stop}, stop
    )
    assert job.status == JobStatus.CANCELLED

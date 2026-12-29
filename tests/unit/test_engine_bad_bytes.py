"""A few bytes of the engine's file that are not UTF-8 never cost the text (ISSUE-067).

The engine can end a segment inside a character it writes as several byte tokens. The
bytes below are made up: plain letters, and the first two of the three bytes of one
character, which is what the engine left at a segment's end in the measured case.
"""

import json
import logging
from pathlib import Path
from types import SimpleNamespace

from dusty.core import Word
from dusty.engine import whisper
from dusty.engine.whisper import parse_whisper_json, read_whisper_json
from dusty.privacy.logging import RedactionFilter

CUT = b"\xe2\x80"  # two of the three bytes of one character, the third never written
JOB = "12345678-1234-1234-1234-123456789abc"


def _token(text: bytes, p: float = 0.9, start: int = 0, end: int = 500) -> bytes:
    return (
        b'{"text": "' + text + b'", "offsets": {"from": %d, "to": %d}, "p": %.2f}' % (start, end, p)
    )


def _segment(text: bytes, tokens: list[bytes], start: int = 0, end: int = 1000) -> bytes:
    return (
        b'{"offsets": {"from": %d, "to": %d}, "text": "' % (start, end)
        + text
        + b'", "tokens": ['
        + b", ".join(tokens)
        + b"]}"
    )


def _engine_file(tmp_path: Path, *segments: bytes) -> Path:
    path = tmp_path / "raw.json"
    path.write_bytes(
        b'{"result": {"language": "nn"}, "transcription": [' + b", ".join(segments) + b"]}"
    )
    return path


def _read(path: Path):
    return read_whisper_json(
        path, model_id="small", task="transcribe", backend="cpu", duration_sec=2.0
    )


CLEAN = _segment(
    b" ab cd",
    [
        _token(b"[_BEG_]"),
        _token(b" ab", 0.4),
        _token(b" c", 0.8, 500, 700),
        _token(b"d", 0.6, 700, 900),
    ],
)


def test_bad_bytes_in_a_segment_text_are_dropped_and_the_rest_is_kept(tmp_path) -> None:
    path = _engine_file(
        tmp_path,
        CLEAN,
        _segment(b" ef g" + CUT, [_token(b" ef"), _token(b" g" + CUT)], 1000, 2000),
    )
    result, bad = _read(path)
    assert bad == 4  # two in the segment's text, the same two in its token
    assert [segment.text for segment in result.segments] == [" ab cd", " ef g"]
    assert result.language == "nn"
    # The damaged segment keeps its plain text only; the clean one keeps its words.
    assert result.segments[1].words == ()
    assert [piece.text for piece in result.segments[0].words] == [" ab", " cd"]


def test_bad_bytes_in_a_token_only_drop_that_segments_word_times(tmp_path) -> None:
    path = _engine_file(tmp_path, _segment(b" hi", [_token(b" h"), _token(b"i" + CUT)]))
    result, bad = _read(path)
    assert bad == 2
    assert result.segments[0].text == " hi"
    assert result.segments[0].words == ()


def test_a_clean_file_reads_as_it_did_before(tmp_path) -> None:
    accented = "café شب".encode()  # valid two-byte characters, made up
    path = _engine_file(
        tmp_path, CLEAN, _segment(b" " + accented, [_token(b" " + accented)], 1000, 2000)
    )
    result, bad = _read(path)
    assert bad == 0
    # The old reading: strict UTF-8, then the same segments and words.
    strict = json.loads(path.read_text(encoding="utf-8"))
    assert [segment.text for segment in result.segments] == [
        part["text"] for part in strict["transcription"]
    ]
    assert result.segments[0].words == (
        Word(" ab", 0.4, 0.0, 0.5),
        Word(" cd", 0.6, 0.5, 0.9),
    )
    assert result.segments[1].words[0].text == " " + accented.decode()
    assert (
        parse_whisper_json(
            path, model_id="small", task="transcribe", backend="cpu", duration_sec=2.0
        )
        == result
    )


def test_an_engine_run_with_bad_bytes_keeps_its_text_and_count(tmp_path, monkeypatch) -> None:
    content = (
        b'{"result": {"language": "nn"}, "transcription": ['
        + _segment(b" ab" + CUT, [_token(b" ab" + CUT)])
        + b"]}"
    )

    def engine(args, **kwargs):
        Path(args[args.index("-of") + 1] + ".json").write_bytes(content)
        return SimpleNamespace(cancelled=False, exit_code=0, elapsed_sec=0.5)

    monkeypatch.setattr(whisper, "run_job_process", engine)
    result = whisper.run_whisper(
        tmp_path / "engine",
        tmp_path / "model.bin",
        tmp_path / "audio.wav",
        tmp_path / "raw",
        model_id="small",
        task="transcribe",
        language="auto",
        threads=4,
        duration_sec=1.0,
        backend="cpu",
        vad_model=None,
        prompt="",
    )
    kept, bad = read_whisper_json(
        tmp_path / "raw.json", model_id="small", task="transcribe", backend="cpu", duration_sec=1.0
    )
    assert bad == 4 and kept.segments[0].text == " ab"
    assert result == whisper.EngineRun(kept, 0.5, None, {}, None, None, 4)


def _allowed(message: str) -> bool:
    record = logging.LogRecord("dusty", logging.INFO, "", 0, message, (), None)
    return RedactionFilter().filter(record)


def test_the_log_keeps_the_count_and_nothing_else() -> None:
    assert _allowed(f"job_id={JOB} engine_bad_bytes=4")
    assert not _allowed(f"job_id={JOB} engine_bad_bytes=4.5x")
    assert not _allowed(f"job_id={JOB} engine_bad_bytes=ab")
    assert not _allowed(f"job_id={JOB} engine_bad_bytes=4 text=ab")


def test_only_a_file_that_is_not_utf8_takes_the_lenient_reading(tmp_path, monkeypatch) -> None:
    taken = []
    lenient = whisper._read_lenient

    def spy(raw: bytes):
        taken.append(len(raw))
        return lenient(raw)

    monkeypatch.setattr(whisper, "_read_lenient", spy)
    clean = _engine_file(tmp_path, CLEAN)
    assert _read(clean)[1] == 0 and taken == []
    damaged = tmp_path / "damaged"
    damaged.mkdir()
    assert _read(_engine_file(damaged, _segment(b" a" + CUT, [_token(b" a" + CUT)])))[1] == 4
    assert len(taken) == 1

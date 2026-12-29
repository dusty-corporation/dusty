"""Check transcript format boundaries, metadata, and caption limits."""

import io
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from docx import Document

from dusty.core import BatchOptions, Job, Segment, Transcript, Word
from dusty.export import render_docx, render_json, render_srt, render_txt, render_vtt
from dusty.queue.outputs import write_outputs
from dusty.queue.storage import load_batch, save_batch


def test_persian_fixture_docx_has_rtl_paragraphs_and_complex_script_font():
    import xml.etree.ElementTree as ET
    import zipfile

    # Synthetic Persian text tests direction; the integration test uses the real fixture.
    text = "ای بس که نباشیم و جهان خواهد بود نی نام ز ما و نی نشان خواهد بود"
    transcript = Transcript((Segment(0, 0, 15, text),), "fa", "transcribe", "tiny", "cpu", 15)
    payload = render_docx(transcript, Path("rubaiyat-fa.wav"))
    assert Document(io.BytesIO(payload)).paragraphs[-1].text.endswith(text)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    body = root.findall("w:body/w:p", ns)[-1]
    assert body.find("w:pPr/w:bidi", ns) is not None
    assert body.find("w:pPr/w:jc", ns) is None
    assert body.find("w:r/w:rPr/w:rtl", ns) is not None
    assert body.find("w:r/w:rPr/w:rFonts", ns).get("{" + ns["w"] + "}cs") == "Arial"


def sample_transcript() -> Transcript:
    return Transcript(
        segments=(
            Segment(0, 0.0, 1.0, "  Hello   world.  "),
            Segment(1, 1.2, 2.0, "Another line."),
            Segment(2, 4.0, 7.0, "This is a later paragraph."),
        ),
        language="en",
        task="transcribe",
        model_id="tiny",
        backend="cpu",
        duration_sec=7.0,
    )


def test_txt_paragraph_gap_and_empty_transcript() -> None:
    transcript = sample_transcript()
    assert render_txt(transcript) == (
        b"Hello world. Another line.\r\n\r\nThis is a later paragraph.\r\n"
    )
    assert render_txt(Transcript((), "en", "transcribe", "tiny", "cpu", 0)) == b""


def test_captions_split_long_text_into_short_lines() -> None:
    words = " ".join(["transcription"] * 20)
    transcript = Transcript((Segment(0, 0, 10, words),), "en", "transcribe", "tiny", "cpu", 10)
    for render in (render_srt, render_vtt):
        content = render(transcript).decode("utf-8")
        assert "00:00:00" in content
        assert "00:00:10" in content
        text_lines = [line for line in content.splitlines() if "transcription" in line]
        assert len(text_lines) > 2
        assert all(len(line) <= 42 for line in text_lines)
    assert render_vtt(transcript).startswith(b"WEBVTT\r\n\r\n")
    assert b"00:00:00,000 -->" in render_srt(transcript)


def test_json_uses_basename_only_and_no_hidden_path() -> None:
    payload = render_json(
        sample_transcript(),
        Path("C:/private/recording.wav"),
        created_utc=datetime(2026, 10, 22, tzinfo=UTC),
    )
    output = json.loads(payload)
    assert output["source_file_name"] == "recording.wav"
    assert output["created_utc"] == "2026-10-22T00:00:00Z"
    assert "C:/private" not in payload.decode("utf-8")
    assert len(output["segments"]) == 3


def test_docx_clears_author_metadata() -> None:
    payload = render_docx(sample_transcript(), Path("recording.wav"))
    document = Document(io.BytesIO(payload))
    assert document.core_properties.author == ""
    assert document.core_properties.last_modified_by == ""
    assert document.paragraphs[0].text == "recording"
    assert any("Hello world." in paragraph.text for paragraph in document.paragraphs)


def test_stdlib_docx_opens_with_escaped_unicode_and_no_timestamps() -> None:
    transcript = Transcript(
        (Segment(0, 0, 2, '<tag> & "سلام" 😀\x01'),), "fa", "transcribe", "tiny", "cpu", 2
    )
    payload = render_docx(transcript, Path("A & B.wav"), timestamps=False)
    document = Document(io.BytesIO(payload))
    assert document.paragraphs[0].text == "A & B"
    assert document.paragraphs[-1].text == '<tag> & "سلام" 😀'
    for name in (
        "author",
        "last_modified_by",
        "comments",
        "title",
        "subject",
        "keywords",
        "category",
        "identifier",
    ):
        assert getattr(document.core_properties, name) == ""


def golden_transcript() -> Transcript:
    return Transcript(
        (Segment(0, 0, 1, "  Hello  world. "), Segment(1, 3, 4, "سلام دنیا")),
        "en",
        "transcribe",
        "tiny",
        "cpu",
        4,
    )


@pytest.mark.parametrize("format_name", ["txt", "srt", "vtt"])
def test_text_format_goldens(format_name: str) -> None:
    root = Path(__file__).resolve().parents[1] / "fixtures/exports"
    render = {"txt": render_txt, "srt": render_srt, "vtt": render_vtt}[format_name]
    expected = (root / f"sample.{format_name}").read_text(encoding="utf-8")
    assert render(golden_transcript()) == expected.replace("\n", "\r\n").encode("utf-8")


def test_json_and_docx_semantic_goldens() -> None:
    root = Path(__file__).resolve().parents[1] / "fixtures/exports"
    created = datetime(2026, 10, 22, tzinfo=UTC)
    transcript = golden_transcript()
    payload = render_json(transcript, Path("sample.wav"), created_utc=created)
    from dusty import __version__

    expected_json = json.loads((root / "sample.json").read_text(encoding="utf-8"))
    expected_json["app_version"] = __version__
    assert json.loads(payload) == expected_json
    expected = json.loads((root / "sample-docx.json").read_text(encoding="utf-8"))
    document = Document(
        io.BytesIO(render_docx(transcript, Path("sample.wav"), created_utc=created))
    )
    assert [paragraph.text for paragraph in document.paragraphs] == expected["paragraphs"]
    font = document.styles["Normal"].font
    assert font.name == expected["font"]
    assert font.size.pt == expected["font_size_pt"]
    for property_name in ("author", "last_modified_by", "comments"):
        assert getattr(document.core_properties, property_name) == expected[property_name]


def test_wrapped_captions_have_only_crlf_and_two_lines_per_cue() -> None:
    transcript = Transcript(
        (Segment(0, 3599.9996, 3609, " ".join(["سلام"] * 80)),),
        "fa",
        "transcribe",
        "tiny",
        "cpu",
        3610,
    )
    for render in (render_srt, render_vtt):
        payload = render(transcript)
        assert b"\n" not in payload.replace(b"\r\n", b"")
        assert b"01:00:00" in payload
        for cue in payload.decode("utf-8").strip().split("\r\n\r\n"):
            lines = cue.split("\r\n")
            timing = next((index for index, line in enumerate(lines) if " --> " in line), None)
            if timing is not None:
                assert 1 <= len(lines[timing + 1 :]) <= 2
                assert all(len(line) <= 42 for line in lines[timing + 1 :])
    assert render_vtt(Transcript((), "en", "transcribe", "tiny", "cpu", 0)) == b"WEBVTT\r\n\r\n"


# Caption times from each segment's words, and words in JSON (ADR 0050)

CREATED = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
LONG = " ".join(f"item{index:02d}" for index in range(30))
CUE = re.compile(r"(\d\d):(\d\d):(\d\d)[,.](\d\d\d) --> (\d\d):(\d\d):(\d\d)[,.](\d\d\d)")


def spoken(text: str, times, start: float = 0.0, end: float = 12.0) -> Segment:
    parts = text.split(" ")
    return Segment(
        0,
        start,
        end,
        " " + text,
        tuple(Word(" " + part, 0.9, a, b) for part, (a, b) in zip(parts, times, strict=True)),
    )


def with_timing(*segments: Segment, timing: str = "letters") -> Transcript:
    value = Transcript(segments, "en", "transcribe", "small", "cpu", 12.0)
    return replace(value, caption_times=timing) if timing != "letters" else value


def cue_times(payload: bytes) -> list[tuple[float, float]]:
    found = []
    for match in CUE.finditer(payload.decode("utf-8")):
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, match.groups())
        found.append((h1 * 3600 + m1 * 60 + s1 + ms1 / 1000, h2 * 3600 + m2 * 60 + s2 + ms2 / 1000))
    return found


def cue_texts(payload: bytes) -> list[str]:
    return [block.split("\r\n", 2)[-1] for block in payload.decode("utf-8").split("\r\n\r\n")]


STEADY = [(1.0 + 0.3 * index, 1.2 + 0.3 * index) for index in range(30)]


def test_letter_timing_is_the_default_even_with_spokens() -> None:
    plain = Transcript((spoken(LONG, STEADY),), "en", "transcribe", "small", "cpu", 12.0)
    assert plain.caption_times == "letters" and plain.confidence_measured
    times = cue_times(render_srt(plain))
    assert times[0][0] == 0.0 and times[-1][1] == 12.0


@pytest.mark.parametrize("render", [render_srt, render_vtt])
def test_timed_captions_start_and_end_with_their_words(render) -> None:
    segment = spoken(LONG, STEADY)
    letters = render(with_timing(segment))
    timed = render(with_timing(segment, timing="words"))
    assert cue_texts(timed) == cue_texts(letters)
    times = cue_times(timed)
    assert len(times) > 1
    assert times[0][0] == 1.0 and times[-1][1] == pytest.approx(STEADY[-1][1])
    assert all(start <= end for start, end in times)
    assert all(times[k][1] <= times[k + 1][0] for k in range(len(times) - 1))


def test_times_stay_inside_the_segment_and_in_order() -> None:
    past_edges = spoken("early late", [(-1.0, 0.5), (11.0, 14.0)], 0.0, 10.0)
    assert cue_times(render_srt(with_timing(past_edges, timing="words"))) == [(0.0, 10.0)]
    backwards = [(5.0, 5.1)] * 15 + [(1.0, 1.1)] * 15
    times = cue_times(render_srt(with_timing(spoken(LONG, backwards), timing="words")))
    assert all(times[k][0] <= times[k + 1][0] for k in range(len(times) - 1))
    assert all(0.0 <= start <= end <= 12.0 for start, end in times)


def test_untimed_or_unmatched_segments_keep_letter_timing() -> None:
    untimed = spoken("one two", [(1.0, 2.0), (None, None)])
    unmatched = Segment(
        0, 0.0, 12.0, " one two three", (Word(" one", 1.0, 1, 2), Word(" two", 1.0, 2, 3))
    )
    bare = Segment(0, 0.0, 12.0, LONG)
    for segment in (untimed, unmatched, bare):
        assert render_srt(with_timing(segment, timing="words")) == render_srt(with_timing(segment))


def test_an_end_without_time_takes_its_start() -> None:
    segment = spoken("one two", [(1.0, 1.5), (2.0, None)])
    assert cue_times(render_srt(with_timing(segment, timing="words"))) == [(1.0, 2.0)]


def test_a_name_before_the_text_does_not_move_caption_times() -> None:
    from dusty.export.formats import _word_cues

    segment = spoken("hello there", [(2.0, 2.5), (3.0, 3.5)])
    assert _word_cues(segment, "Ann: ") == [(2.0, 3.5, "Ann: hello there")]


# Words in JSON


def json_value(value: Transcript, **kwargs) -> dict:
    return json.loads(render_json(value, Path("talk.wav"), created_utc=CREATED, **kwargs))


def test_json_has_no_words_unless_asked() -> None:
    value = with_timing(spoken("one two", [(1.0, 1.5), (2.0, 2.5)]))
    plain = render_json(value, Path("talk.wav"), created_utc=CREATED)
    assert plain == render_json(value, Path("talk.wav"), created_utc=CREATED, words=False)
    assert b'"words"' not in plain and json.loads(plain)["schema_version"] == 1


def test_json_words_carry_text_times_and_measured_confidence() -> None:
    segment = Segment(
        0,
        0.0,
        3.0,
        " Hello, there.",
        (Word(" Hello,", 0.61234, 0.12345, 0.5), Word(" there.", 0.9, 0.6, None)),
    )
    found = json_value(with_timing(segment), words=True)
    assert found["schema_version"] == 1
    assert found["segments"][0]["words"] == [
        {"text": "Hello,", "start": 0.123, "end": 0.5, "confidence": 0.612},
        {"text": "there.", "start": 0.6, "end": None, "confidence": 0.9},
    ]
    fixed = replace(with_timing(segment), confidence_measured=False)
    assert [list(item) for item in json_value(fixed, words=True)["segments"][0]["words"]] == [
        ["text", "start", "end"],
        ["text", "start", "end"],
    ]


def test_a_schema_1_reader_reads_the_same_with_words() -> None:
    value = with_timing(spoken("one two", [(1.0, 1.5), (2.0, 2.5)]))

    def schema_1(found: dict) -> list[tuple]:
        assert found["schema"] == "dusty.transcript" and found["schema_version"] == 1
        return [
            (item["index"], item["start"], item["end"], item["text"]) for item in found["segments"]
        ]

    assert schema_1(json_value(value, words=True)) == schema_1(json_value(value))


# The batch choice


def test_the_choice_is_off_by_default_and_reaches_the_json(tmp_path) -> None:
    assert not BatchOptions("tiny", tmp_path).json_words
    with pytest.raises(ValueError):
        BatchOptions("tiny", tmp_path, json_words="yes")  # type: ignore[arg-type]
    value = with_timing(spoken("one two", [(1.0, 1.5), (2.0, 2.5)]))
    options = BatchOptions("tiny", tmp_path / "out", formats=("json",), json_words=True)
    write_outputs(Job(tmp_path / "talk.wav"), options, value)
    found = json.loads((tmp_path / "out/talk.json").read_text(encoding="utf-8"))
    assert [item["text"] for item in found["segments"][0]["words"]] == ["one", "two"]


def test_saved_queues_hold_the_choice_only_while_on(tmp_path) -> None:
    state = tmp_path / "queue.json"
    save_batch(state, BatchOptions("tiny", tmp_path / "out"), [Job(tmp_path / "a.wav")])
    assert "json_words" not in json.loads(state.read_text(encoding="utf-8"))["options"]
    chosen = BatchOptions("tiny", tmp_path / "out", formats=("json",), json_words=True)
    save_batch(state, chosen, [Job(tmp_path / "a.wav")])
    assert json.loads(state.read_text(encoding="utf-8"))["options"]["json_words"] is True
    loaded = load_batch(state)
    assert loaded is not None and loaded[0] == chosen


def test_the_1_2_0_golden_transcripts_keep_letter_timing() -> None:
    from tools import make_output_goldens as goldens

    for value in goldens.transcripts().values():
        for render in (render_srt, render_vtt):
            assert render(replace(value, caption_times="words")) == render(value)

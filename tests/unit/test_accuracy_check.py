"""The accuracy tool's clean-up rule, references, pins and gate (docs/dev/engine-accuracy.md)."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import accuracy_check as A

SOURCES = A.load_sources()


def test_the_rule_is_fixed_on_known_inputs() -> None:
    assert A.scoring_tokens("Hello, World! It’s 4 o'clock.") == [
        "hello",
        "world",
        "it's",
        "4",
        "o'clock",
    ]
    assert A.scoring_tokens("well (laughs) [noise] <unk> {breath} /uh/ fine") == ["well", "fine"]
    assert A.scoring_tokens("'quoted' -dash- mm-hmm x-ray") == ["quoted", "dash", "mm-hmm", "x-ray"]
    assert A.scoring_tokens("Café naïve") == ["caf", "na", "ve"]
    assert A.counted(["um", "so", "uh-huh", "mm-hmm", "yes", "Hmm", "hmm"]) == ["so", "yes", "Hmm"]


def test_alignment_splits_errors_the_same_way_every_time() -> None:
    kinds = lambda ref, hyp: [op[0] for op in A.alignment(ref.split(), hyp.split())]  # noqa: E731
    assert kinds("a b c", "a x c") == ["ok", "sub", "ok"]
    assert kinds("a b c", "a c") == ["ok", "del", "ok"]
    assert kinds("a c", "a b c") == ["ok", "ins", "ok"]
    assert kinds("a b", "") == ["del", "del"]
    assert kinds("", "a") == ["ins"]
    # A tie between a substitution and a dropped and an added token goes to the substitution.
    assert kinds("a b", "a c") == ["ok", "sub"]


def test_item_counts_use_the_spans_and_count_fallback_tokens() -> None:
    references = [(1.0, 2.0, "the cat sat"), (2.0, 3.0, "on the mat")]
    spoken = [
        A.Spoken(0.0, 0.5, "before"),  # before the span
        A.Spoken(1.0, 1.4, "The"),
        A.Spoken(1.4, 1.8, "cat, um,"),
        A.Spoken(2.0, 3.0, "sat on a mat", fallback=True),
        A.Spoken(3.2, 3.6, "after"),  # after the span
    ]
    row = A.item_counts(references, spoken, A.whole_span(references))
    assert row == {
        "words": 6,
        "errors": 1,
        "substituted": 1,
        "dropped": 0,
        "added": 0,
        "fallback_words": 4,
    }


def test_a_segment_without_times_for_its_words_keeps_its_text() -> None:
    unit = lambda text, start, end: SimpleNamespace(text=text, start=start, end=end)  # noqa: E731
    segments = [
        SimpleNamespace(start=0.0, end=2.0, text=" no times", words=()),
        SimpleNamespace(
            start=2.0,
            end=4.0,
            text=" a b c",
            words=(unit(" a", 2.0, 2.5), unit(" b", None, None), unit(" c", 3.0, None)),
        ),
    ]
    pieces = A.engine_pieces(segments)
    assert pieces == [
        A.Spoken(0.0, 2.0, " no times", fallback=True),
        A.Spoken(2.0, 2.5, " a"),
        A.Spoken(2.0, 4.0, " b", fallback=True),
        A.Spoken(3.0, 3.0, " c"),
    ]


def test_meeting_references_keep_timed_words_only(tmp_path: Path) -> None:
    annotations = tmp_path / "manual.zip"
    words = (
        '<nite:root xmlns:nite="http://nite.sourceforge.net/">'
        '<w starttime="10.0" endtime="10.5">Hello</w>'
        '<w starttime="10.5" endtime="10.6" punc="true">.</w>'
        '<vocalsound starttime="11.0" endtime="11.5" type="laugh"/>'
        "<w>untimed</w>"
        '<w starttime="12.0">late</w>'
        "</nite:root>"
    )
    with zipfile.ZipFile(annotations, "w") as archive:
        archive.writestr("words/XY1234a.B.words.xml", words.replace("Hello", "Second"))
        archive.writestr("words/XY1234a.A.words.xml", words)
        archive.writestr("words/XY9999a.A.words.xml", words.replace("Hello", "Other"))
    found = A.meeting_references(annotations, "XY1234a")
    assert found == [
        (10.0, 10.5, "Hello"),
        (12.0, 12.0, "late"),
        (10.0, 10.5, "Second"),
        (12.0, 12.0, "late"),
    ]
    assert A.inside(found, (10.0, 12.0)) == [
        (0.0, 0.5, "Hello"),
        (0.0, 0.5, "Second"),
        (2.0, 2.0, "late"),
        (2.0, 2.0, "late"),
    ]
    with pytest.raises(SystemExit, match="manual.zip has no timed words for ZZ0000a"):
        A.meeting_references(annotations, "ZZ0000a")


def test_conversation_references_read_both_lists(tmp_path: Path) -> None:
    for part, utterance in (("dev", "u1"), ("test", "u2")):
        (tmp_path / part).mkdir()
        (tmp_path / part / "text").write_text(f"{utterance} said in {part}\nempty\n", "utf-8")
        (tmp_path / part / "segments").write_text(
            f"{utterance} REC-1 5.0 6.5\nother REC-2 1.0 2.0\n", "utf-8"
        )
    assert A.conversation_references(tmp_path, "REC-1") == [
        (5.0, 6.5, "said in dev"),
        (5.0, 6.5, "said in test"),
    ]


def test_the_read_chapter_matches_its_pinned_fingerprint() -> None:
    item = next(i for i in SOURCES["items"] if i["source"] == "librivox")
    timed, spans = A.item_references(Path("unused"), item)
    assert spans == [(8.0, 248.0), (256.0, 334.0), (343.0, 642.0)]
    assert A.references_sha256(timed) == item["references_sha256"]


def test_the_pinned_set_is_version_one_and_whole() -> None:
    items = SOURCES["items"]
    assert SOURCES["version"] == 1
    assert len(items) == 25 and len({i["item"] for i in items}) == 25
    assert {i["collection"] for i in items} == {
        "meeting, headset",
        "meeting, distant",
        "conversation",
        "read",
    }
    for item in items:
        if item["source"] == "librivox":
            assert (A.REPOSITORY / item["audio"]).is_file()
            continue
        assert item["audio"] in SOURCES["files"]
        assert item["annotations"] in SOURCES["files"] or item["source"] == "edacc"
        assert len(item["excerpt"]) == 2 and item["excerpt"][0] < item["excerpt"][1]
    # Both views of one meeting are one group, so the range resamples them together.
    meetings: dict[str, set[str]] = {}
    for item in items:
        if item["source"] == "ami":
            meetings.setdefault(item["meeting"], set()).add(item["group"])
    assert all(len(groups) == 1 for groups in meetings.values())
    assert all(set(pin) == {"bytes", "sha256"} for pin in SOURCES["files"].values())
    assert set(SOURCES["sources"]) == {"ami", "edacc", "librivox"}


def test_every_file_is_held_to_its_pin_and_named_without_its_folder(tmp_path: Path) -> None:
    body = b"pinned bytes"
    pin = {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    sources = {"files": {"one/file.wav": pin}}
    with pytest.raises(SystemExit) as missing:
        A.verify_sources(tmp_path, sources)
    assert str(missing.value) == "one/file.wav is missing from the data folder"
    (tmp_path / "one").mkdir()
    (tmp_path / "one/file.wav").write_bytes(b"other bytes!")
    with pytest.raises(SystemExit) as differs:
        A.verify_sources(tmp_path, sources)
    assert str(differs.value) == "one/file.wav differs from its pinned size and SHA-256"
    assert str(tmp_path) not in str(differs.value)
    (tmp_path / "one/file.wav").write_bytes(body)
    A.verify_sources(tmp_path, sources)


def record(errors: list[int], dropped: int = 0, **extra: object) -> dict:
    items = {
        f"i{n}": {
            "words": 100,
            "errors": e,
            "substituted": e - dropped,
            "dropped": dropped,
            "added": 0,
            "fallback_words": 0,
            "group": f"g{n % 2}",
            "collection": "conversation",
            "audio_seconds": 480.0,
            "process_seconds": 60.0,
            "language": "en",
        }
        for n, e in enumerate(errors)
    }
    base = {"model": "small", "backend": "metal", "sources_sha256": "s"}
    base["settings"] = {"skip_long_silences": False}
    return base | {"model_sha256": "m", "engine_sha256": "e", "items": items} | extra


def test_noise_fixes_the_tolerance_before_any_comparison() -> None:
    same = [record([10, 20]), record([10, 20]), record([10, 20])]
    assert A.noise(same) == {"noise": 0.0, "tolerance": 0.10}
    spread = [record([10, 20]), record([11, 20])]
    assert A.noise(spread) == pytest.approx({"noise": 0.5, "tolerance": 1.0})
    with pytest.raises(SystemExit):
        A.noise([record([10, 20])])
    with pytest.raises(SystemExit):
        A.noise([record([10, 20]), record([10, 20], model="tiny")])
    with pytest.raises(SystemExit):
        A.noise([record([10, 20]), record([10, 20], settings={"skip_long_silences": True})])


def test_the_gate_is_one_sided_and_warns_on_odd_moves() -> None:
    baseline = record([10, 20], tolerance=0.5)
    failed, lines = A.compare(record([10, 20]), baseline)
    assert not failed and len(lines) == 1
    failed, lines = A.compare(record([12, 20]), baseline)
    assert failed and "REGRESSION" in lines[1]
    failed, lines = A.compare(record([9, 19]), baseline)
    assert not failed and lines[1].startswith("Warning: better")
    failed, lines = A.compare(record([10, 20], dropped=2), record([10, 20], tolerance=0.5))
    assert not failed and lines[1].startswith("Warning: dropped")
    with pytest.raises(SystemExit, match="measure the noise first"):
        A.compare(record([10, 20]), record([10, 20]))
    with pytest.raises(SystemExit, match="same model"):
        A.compare(record([10, 20], backend="cpu"), baseline)
    # Each setting has its own baseline.
    with pytest.raises(SystemExit, match="and setting"):
        A.compare(record([10, 20], settings={"skip_long_silences": True}), baseline)


def test_off_and_on_are_shown_side_by_side() -> None:
    off = record([10, 20], dropped=1)
    on = record([12, 20], dropped=3, settings={"skip_long_silences": True})
    lines = A.beside(off, on)
    assert lines[0] == "small on metal: Skip long silences off | on"
    assert lines[1] == "all: words wrong 15.00 | 16.00; dropped 1.00 | 3.00; added 0.00 | 0.00"
    with pytest.raises(SystemExit, match="off first"):
        A.beside(on, off)


def test_figures_come_from_the_counts_alone() -> None:
    rows = record([10, 30, 20, 40])["items"].values()
    assert A.pooled(rows) == pytest.approx(25.0)
    low, high = A.group_range(list(rows))
    assert 15.0 <= low <= 25.0 <= high <= 35.0
    assert A.group_range(list(rows)) == (low, high)
    text = "\n".join(A.summary(record([10, 30])))
    assert "regression baseline on tuning items; not a figure for the public" in text
    assert "minutes per hour of audio 7.50" in text


def test_the_summary_counts_items_taken_for_another_language() -> None:
    made = record([10, 20, 30])
    made["items"]["i1"]["language"] = "de"
    assert "items taken for another language than English: 1" in A.summary(made)


def test_the_baseline_is_written_from_the_noise_and_never_overwritten(tmp_path: Path) -> None:
    runs = []
    for n, errors in enumerate(([10, 20], [11, 20], [10, 20])):
        path = tmp_path / f"measured-{n}.json"
        path.write_text(json.dumps(record(errors)), encoding="utf-8")
        runs.append(str(path))
    out = tmp_path / "baseline.json"
    assert A.command_line(["baseline", str(out), *runs]) == 0
    made = json.loads(out.read_text(encoding="utf-8"))
    assert made["noise"] == pytest.approx(0.5) and made["tolerance"] == pytest.approx(1.0)
    assert made["runs_pooled"] == [15.0, 15.5, 15.0]
    assert made["items"] == record([10, 20])["items"]
    failed, _lines = A.compare(record([11, 20]), made)
    assert not failed
    with pytest.raises(SystemExit, match="nothing is overwritten"):
        A.command_line(["baseline", str(out), *runs])


def test_the_tool_imports_and_scores_where_there_is_no_resource_module() -> None:
    """Windows has no "resource" module; the tool must still import, score, and record no
    peak there."""
    code = (
        "import sys; sys.modules['resource'] = None\n"
        "from tools import accuracy_check as A\n"
        "row = A.item_counts([(0.0, 1.0, 'a b')], [A.Spoken(0.0, 1.0, 'a c')], [(0.0, 1.0)])\n"
        "assert row['errors'] == 1 and A.child_peak() is None\n"
    )
    subprocess.check_output(
        [sys.executable, "-c", code],
        cwd=A.REPOSITORY,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
    )


def test_windows_records_no_peak(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(A.sys, "platform", "win32")
    assert A.child_peak() is None


def test_a_relative_data_folder_is_given_to_the_decoder_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def stop(data: Path, _sources: dict) -> None:
        seen.append(data)
        raise SystemExit("stopped after the pins")

    monkeypatch.setattr(A, "verify_sources", stop)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="stopped after the pins"):
        A.measure(Path("data"), "tiny", "cpu", {"files": {}, "items": []})
    assert seen == [tmp_path.resolve() / "data"]


def test_a_record_is_never_overwritten(tmp_path: Path) -> None:
    out = tmp_path / "record.json"
    out.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="nothing is overwritten"):
        A.command_line(
            ["measure", "--data", str(tmp_path), "--model", "small"]
            + ["--backend", "cpu", "--out", str(out)]
        )
    assert out.read_text(encoding="utf-8") == "{}"


def test_the_tool_opens_no_network_and_imports_no_add_on() -> None:
    source = Path(A.__file__).read_text(encoding="utf-8")
    modules = set(re.findall(r"^\s*(?:from|import)\s+([\w.]+)", source, re.M))
    assert "dusty.engine.whisper" in modules and "zipfile" in modules
    assert not {m for m in modules if m.split(".")[0] in {"socket", "urllib", "http", "ssl"}}
    assert not {m for m in modules if "addons" in m or m.startswith("dusty_fetch")}
    assert json.loads(A.SOURCES.read_text(encoding="utf-8")) == SOURCES

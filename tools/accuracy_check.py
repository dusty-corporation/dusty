"""Words wrong for Dusty's engine on a fixed public set (docs/dev/engine-accuracy.md).

    python -m tools.accuracy_check measure --data FOLDER --model small --backend metal \\
        --out RECORD.json
    python -m tools.accuracy_check noise RECORD.json RECORD.json RECORD.json
    python -m tools.accuracy_check summarize RECORD.json [--against BASELINE.json]

The figures are a regression baseline on tuning items, never a figure for the
public. This tool opens no network connection: FOLDER holds the public source
files, put there by hand as the document says, and every file is held to its
pinned size and SHA-256 (tools/accuracy-sources.json) before use. Each item is
decoded by Dusty's own FFmpeg call, cut to its excerpt, given to Dusty's own
engine call at the app's default settings, and read back by Dusty's own reader.
It does not take the app's language step of ADR 0049, so the engine detects the
language itself on the excerpt, as the app did before that step.
Records hold counts only: no recognised text, no reference text and no folder names.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import random
import re
import sys
import tempfile
import time
import wave
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from dusty.core.types import EngineBackend

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCES = Path(__file__).with_name("accuracy-sources.json")
SAMPLES_PER_SECOND = 16000
MINIMUM_TOLERANCE = 0.10  # points of words wrong
RESAMPLES = 10000
PURPOSE = "regression baseline on tuning items; not a figure for the public"
RULE = "markup removed, lower case, [a-z0-9'-] runs, fillers and listener sounds left out"

# The clean-up rule, the same on both sides (the one our earlier engine measurements used,
# raw: numbers are not rewritten). Fillers and listener sounds are left out of both.
FILLERS = frozenset({"um", "uh", "uhm", "umm", "uhh", "er", "erm", "ah"})
LISTENER_SOUNDS = frozenset(
    {"mm", "mm-hmm", "mmhmm", "mhm", "mm-hm", "hmm", "hm", "mm-mm", "uh-huh"}
)
_MARKUP = re.compile(r"\([^)]*\)|\[[^\]]*\]|<[^>]*>|\{[^}]*\}|/[^/\s]*/")


def scoring_tokens(text: str) -> list[str]:
    """Markup spans removed, lower case, curly apostrophes made plain, then each stretch of
    letters, digits, apostrophes and hyphens with apostrophes and hyphens stripped at
    both ends. Fillers and listener sounds stay here; ``counted`` leaves them out."""
    text = _MARKUP.sub(" ", text)
    text = text.lower().replace("’", "'")
    text = re.sub(r"[()\[\]]", "", text)
    return [t.strip("'-") for t in re.findall(r"[a-z0-9'-]+", text) if t.strip("'-")]


def counted(tokens: Iterable[str]) -> list[str]:
    return [t for t in tokens if t not in FILLERS and t not in LISTENER_SOUNDS]


def alignment(ref: Sequence[str], hyp: Sequence[str]) -> list[tuple[str, int | None, int | None]]:
    """Edit-distance alignment as ("ok" | "sub" | "del" | "ins", ref index, hyp index).

    Ties go to a match or substitution, then to a dropped token, then to an added one,
    walking back from the end, so the split of errors is fixed."""
    n, m = len(ref), len(hyp)
    cost = [list(range(m + 1))]
    for i in range(1, n + 1):
        row = [i] + [0] * m
        above = cost[i - 1]
        expected = ref[i - 1]
        for j in range(1, m + 1):
            row[j] = min(above[j] + 1, row[j - 1] + 1, above[j - 1] + (expected != hyp[j - 1]))
        cost.append(row)
    ops: list[tuple[str, int | None, int | None]] = []
    i, j = n, m
    while i or j:
        if i and j and cost[i][j] == cost[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]):
            ops.append(("ok" if ref[i - 1] == hyp[j - 1] else "sub", i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i and cost[i][j] == cost[i - 1][j] + 1:
            ops.append(("del", i - 1, None))
            i -= 1
        else:
            ops.append(("ins", None, j - 1))
            j -= 1
    return ops[::-1]


Timed = tuple[float, float, str]


@dataclass(frozen=True)
class Spoken:
    """One timed piece of the engine's output, and whether it came by the fallback
    (a segment without usable times for its words, scored with the segment's own times)."""

    start: float
    end: float
    text: str
    fallback: bool = False


def item_counts(
    references: Sequence[Timed], spoken: Sequence[Spoken], spans: Sequence[tuple[float, float]]
) -> dict[str, int]:
    """Counts for one item. References are scored in time order; a spoken piece counts
    when its midpoint lies inside one of the spans."""
    ref = counted(t for _a, _b, text in sorted(references) for t in scoring_tokens(text))
    hyp: list[str] = []
    fallback = 0
    for piece in spoken:
        middle = (piece.start + piece.end) / 2
        if any(lo <= middle <= hi for lo, hi in spans):
            tokens = counted(scoring_tokens(piece.text))
            hyp += tokens
            fallback += len(tokens) if piece.fallback else 0
    ops = alignment(ref, hyp)
    return {
        "words": len(ref),
        "errors": sum(op[0] != "ok" for op in ops),
        "substituted": sum(op[0] == "sub" for op in ops),
        "dropped": sum(op[0] == "del" for op in ops),
        "added": sum(op[0] == "ins" for op in ops),
        "fallback_words": fallback,
    }


def whole_span(references: Sequence[Timed]) -> list[tuple[float, float]]:
    """From the first reference start to the last reference end."""
    ordered = sorted(references)
    return [(ordered[0][0], max(b for _a, b, _t in ordered))]


# References from each source's own annotation files.


def inside(timed: Iterable[Timed], excerpt: Sequence[float]) -> list[Timed]:
    """Pieces wholly inside the excerpt, in the excerpt's own time."""
    start, end = excerpt
    return sorted((a - start, b - start, t) for a, b, t in timed if a >= start and b <= end)


def meeting_references(annotations: Path, meeting: str) -> list[Timed]:
    """The AMI manual annotations' timed words of one meeting (punctuation and vocal
    sounds left out), every participant's file in name order."""
    found: list[Timed] = []
    name = re.compile(rf"words/{re.escape(meeting)}\.[A-Z]\.words\.xml")
    with zipfile.ZipFile(annotations) as archive:
        members = sorted(n for n in archive.namelist() if name.fullmatch(n))
        if not members:
            raise SystemExit(f"{annotations.name} has no timed words for {meeting}")
        for member in members:
            for element in ET.fromstring(archive.read(member)):
                start = element.get("starttime")
                if element.tag.rsplit("}", 1)[-1] != "w" or element.get("punc") == "true":
                    continue
                if start is None:
                    continue
                end = element.get("endtime")
                found.append((float(start), float(end or start), element.text or ""))
    return found


def conversation_references(folder: Path, recording: str) -> list[Timed]:
    """EdAcc's own segments and their text, from its dev and test lists."""
    found: list[Timed] = []
    for part in ("dev", "test"):
        lines = (folder / part / "text").read_text(encoding="utf-8").splitlines()
        text = dict(line.split(" ", 1) for line in lines if " " in line)
        for line in (folder / part / "segments").read_text(encoding="utf-8").splitlines():
            utterance, source, begin, finish = line.split()[:4]
            if source == recording:
                found.append((float(begin), float(finish), text.get(utterance, "")))
    return found


def read_references(reference: Path, spans: Path) -> tuple[list[Timed], list[tuple[float, float]]]:
    """The read chapter: each scored span with its lines of the source text."""
    lines = reference.read_text(encoding="utf-8").splitlines()
    timed: list[Timed] = []
    for span in json.loads(spans.read_text(encoding="utf-8"))["spans"]:
        text = "\n".join(lines[span["first_line"] - 1 : span["last_line"]])
        timed.append((span["start_ms"] / 1000, span["end_ms"] / 1000, text))
    return timed, [(a, b) for a, b, _t in timed]


# Sources.


def file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def load_sources(path: Path = SOURCES) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def verify_sources(data: Path, sources: dict[str, Any]) -> None:
    """Every pinned file is present with its size and SHA-256. Names files, never folders."""
    for name, pin in sorted(sources["files"].items()):
        path = data / name
        if not path.is_file():
            raise SystemExit(f"{name} is missing from the data folder")
        if path.stat().st_size != pin["bytes"] or file_sha256(path) != pin["sha256"]:
            raise SystemExit(f"{name} differs from its pinned size and SHA-256")


def item_references(
    data: Path, item: dict[str, Any]
) -> tuple[list[Timed], list[tuple[float, float]]]:
    """References in the excerpt's time, and the spans where spoken pieces count."""
    source = item["source"]
    if source == "ami":
        timed = inside(
            meeting_references(data / item["annotations"], item["meeting"]), item["excerpt"]
        )
        return timed, whole_span(timed)
    if source == "edacc":
        timed = inside(
            conversation_references(data / item["annotations"], item["recording"]), item["excerpt"]
        )
        return timed, whole_span(timed)
    if source == "librivox":
        return read_references(REPOSITORY / item["reference"], REPOSITORY / item["spans"])
    raise SystemExit(f"No references for {source}")


def references_sha256(references: Sequence[Timed]) -> str:
    """The pinned fingerprint of an item's scored reference tokens, in order."""
    tokens = counted(t for _a, _b, text in sorted(references) for t in scoring_tokens(text))
    return hashlib.sha256("\n".join(tokens).encode("utf-8")).hexdigest()


# The engine, through Dusty's own calls.


def excerpt_wav(source: Path, excerpt: Sequence[float] | None, folder: Path) -> tuple[Path, float]:
    """Decoded by Dusty's FFmpeg call as the app decodes, then cut to the excerpt."""
    from dusty.engine.binaries import ffmpeg_path
    from dusty.engine.ffmpeg import transcode_audio
    from dusty.runtime_paths import resolve_paths

    whole = folder / "whole.wav"
    transcode_audio(ffmpeg_path(resolve_paths().bin_dir), source, whole)
    with wave.open(str(whole), "rb") as reader:
        if (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) != (
            SAMPLES_PER_SECOND,
            1,
            2,
        ):
            raise SystemExit("Dusty's decoder did not give 16 kHz mono 16-bit audio")
        frames = reader.getnframes()
        first, last = (
            (0, frames)
            if excerpt is None
            else (
                int(round(excerpt[0] * SAMPLES_PER_SECOND)),
                min(frames, int(round(excerpt[1] * SAMPLES_PER_SECOND))),
            )
        )
        reader.setpos(first)
        samples = reader.readframes(last - first)
    whole.unlink()
    cut = folder / "excerpt.wav"
    with wave.open(str(cut), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(SAMPLES_PER_SECOND)
        writer.writeframes(samples)
    return cut, (last - first) / SAMPLES_PER_SECOND


def engine_pieces(segments: Iterable[Any]) -> list[Spoken]:
    """The engine's timed words. A segment the reader gave no usable times for its words
    keeps its text, timed by the segment (counted as fallback words); any of its words
    without a start takes its segment's times."""
    pieces: list[Spoken] = []
    for segment in segments:
        if not segment.words:
            pieces.append(Spoken(segment.start, segment.end, segment.text, fallback=True))
            continue
        for unit in segment.words:
            if unit.start is None:
                pieces.append(Spoken(segment.start, segment.end, unit.text, fallback=True))
            else:
                end = unit.end if unit.end is not None else unit.start
                pieces.append(Spoken(unit.start, end, unit.text))
    return pieces


def engine_settings(model: str, skip_long_silences: bool = False) -> dict[str, Any]:
    from dusty.core import BatchOptions
    from dusty.queue.coordinator import engine_prompt

    options = BatchOptions(model_id=model, output_dir=Path("."), vad=skip_long_silences)
    prompt, carry = engine_prompt(options)
    return {
        "language": options.language,
        "task": options.task,
        "threads": options.threads,
        "skip_long_silences": options.vad,
        "hints": bool(prompt),
        "carry_prompt": carry,
    }


def transcribe(
    wav: Path, seconds: float, model: str, backend: str, folder: Path, skip_long_silences: bool
) -> tuple[Any, float]:
    from dusty.core import BatchOptions
    from dusty.engine.binaries import whisper_path
    from dusty.engine.whisper import parse_whisper_json, run_whisper
    from dusty.models import ModelRegistry, load_manifest
    from dusty.queue.coordinator import engine_prompt
    from dusty.runtime_paths import resolve_paths

    places = resolve_paths()
    registry = ModelRegistry(load_manifest(places.resources_dir / "models.json"), places.models_dir)
    options = BatchOptions(model_id=model, output_dir=folder, vad=skip_long_silences)
    prompt, carry = engine_prompt(options)
    # As the app's queue chooses it: the voice detection model only with the option on.
    vad = registry.vad_path() if options.vad else None
    done = run_whisper(
        whisper_path(places.bin_dir, cast("EngineBackend", backend)),
        registry.model_path(model),
        wav,
        folder / "raw",
        model_id=model,
        task=options.task,
        language=options.language,
        threads=options.threads,
        duration_sec=seconds,
        backend=cast("EngineBackend", backend),
        vad_model=vad,
        prompt=prompt,
        carry_prompt=carry,
    )
    output = parse_whisper_json(
        folder / "raw.json",
        model_id=model,
        task=options.task,
        backend=cast("EngineBackend", backend),
        duration_sec=seconds,
    )
    return output, done.process_sec


def child_peak() -> int | None:
    """The largest resident memory of the engine's processes, in bytes, or None where the
    standard library has no record of it (Windows)."""
    # Checked first, so that type checkers for Windows, where the module does not exist,
    # skip what follows.
    if sys.platform == "win32":
        return None
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return peak * (1 if sys.platform == "darwin" else 1024)


def measure(
    data: Path,
    model: str,
    backend: str,
    sources: dict[str, Any],
    skip_long_silences: bool = False,
) -> dict[str, Any]:
    from dusty.engine.binaries import whisper_path
    from dusty.models import ModelRegistry, load_manifest
    from dusty.runtime_paths import resolve_paths

    # Dusty's decoder runs in its own folder, so every source is named by its full path.
    data = data.resolve()
    verify_sources(data, sources)
    places = resolve_paths()
    registry = ModelRegistry(load_manifest(places.resources_dir / "models.json"), places.models_dir)
    items: dict[str, Any] = {}
    for item in sources["items"]:
        references, spans = item_references(data, item)
        if references_sha256(references) != item["references_sha256"]:
            raise SystemExit(f"{item['item']}: references differ from their pinned fingerprint")
        audio = REPOSITORY / item["audio"] if item["source"] == "librivox" else data / item["audio"]
        with tempfile.TemporaryDirectory(prefix="dusty-accuracy-") as temporary:
            folder = Path(temporary)
            wav, seconds = excerpt_wav(audio, item.get("excerpt"), folder)
            output, process_sec = transcribe(
                wav, seconds, model, backend, folder, skip_long_silences
            )
        row: dict[str, Any] = dict(item_counts(references, engine_pieces(output.segments), spans))
        row |= {
            "group": item["group"],
            "collection": item["collection"],
            "audio_seconds": round(seconds, 3),
            "process_seconds": round(process_sec, 3),
            "language": output.language,
        }
        items[item["item"]] = row
        print(f"{item['item']} done", flush=True)
    return {
        "purpose": PURPOSE,
        "rule": RULE,
        "sources_sha256": file_sha256(SOURCES),
        "model": model,
        "model_sha256": file_sha256(registry.model_path(model)),
        "engine_sha256": file_sha256(whisper_path(places.bin_dir, cast("EngineBackend", backend))),
        "backend": backend,
        "settings": engine_settings(model, skip_long_silences),
        "machine": {"system": platform.system(), "machine": platform.machine()},
        "peak_child_resident": child_peak(),
        "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "items": items,
    }


# Figures from a record's counts alone.


def pooled(rows: Iterable[dict[str, Any]], field: str = "errors") -> float:
    rows = list(rows)
    words = sum(r["words"] for r in rows)
    return 100.0 * sum(r[field] for r in rows) / words if words else 0.0


def group_range(rows: Sequence[dict[str, Any]], seed: int = 20261201) -> tuple[float, float]:
    """95% range of pooled words wrong, resampling whole groups (both views of one
    meeting are one group)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r["group"], []).append(r)
    keys = sorted(groups)
    draw = random.Random(seed)
    values = sorted(
        pooled(r for _ in keys for r in groups[draw.choice(keys)]) for _ in range(RESAMPLES)
    )
    return values[int(0.025 * RESAMPLES)], values[int(0.975 * RESAMPLES) - 1]


def silences(record: dict[str, Any]) -> str:
    return "on" if record["settings"]["skip_long_silences"] else "off"


def collection_parts(rows: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """All items, each collection, and both meeting views together."""
    collections = sorted({r["collection"] for r in rows})
    meetings = [r for r in rows if r["collection"].startswith("meeting")]
    parts = [("all", rows), *((c, [r for r in rows if r["collection"] == c]) for c in collections)]
    return [*parts, ("meeting, both views", meetings)] if meetings else parts


def summary(record: dict[str, Any]) -> list[str]:
    rows = list(record["items"].values())
    lines = [
        f"{record['model']} on {record['backend']}, Skip long silences {silences(record)}: "
        f"{PURPOSE}.",
        f"{len(rows)} items, {len({r['group'] for r in rows})} groups, "
        f"{sum(r['words'] for r in rows)} reference words",
    ]
    for name, part in collection_parts(rows):
        low, high = group_range(part)
        lines.append(
            f"{name}: words wrong {pooled(part):.2f}% (95% over groups {low:.2f} to {high:.2f}); "
            f"substituted {pooled(part, 'substituted'):.2f}, "
            f"dropped {pooled(part, 'dropped'):.2f}, added {pooled(part, 'added'):.2f}"
        )
    audio = sum(r["audio_seconds"] for r in rows)
    busy = sum(r["process_seconds"] for r in rows)
    lines.append(f"minutes per hour of audio {60 * busy / audio:.2f}")
    lines.append(f"fallback words {sum(r['fallback_words'] for r in rows)}")
    other = sum(r.get("language", "en") != "en" for r in rows)
    lines.append(f"items taken for another language than English: {other}")
    return lines


def noise(records: Sequence[dict[str, Any]]) -> dict[str, float]:
    """The largest gap in pooled words wrong between identical measurements, and the
    tolerance fixed from it before any comparison."""
    if (
        len(records) < 2
        or len(
            {
                (
                    r["model"],
                    r["backend"],
                    r["model_sha256"],
                    r["engine_sha256"],
                    r["sources_sha256"],
                    silences(r),
                )
                for r in records
            }
        )
        != 1
    ):
        raise SystemExit(
            "Noise needs two or more measurements of the same model, engine, set and setting"
        )
    values = [pooled(r["items"].values()) for r in records]
    spread = max(values) - min(values)
    return {"noise": spread, "tolerance": max(2 * spread, MINIMUM_TOLERANCE)}


def baseline_record(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """A baseline: the first measurement, with the noise and tolerance fixed from all of
    them and each one's pooled words wrong."""
    fixed = noise(records)
    pooled_runs = [round(pooled(r["items"].values()), 4) for r in records]
    return dict(records[0]) | fixed | {"runs_pooled": pooled_runs}


def compare(record: dict[str, Any], baseline: dict[str, Any]) -> tuple[bool, list[str]]:
    """One-sided gate: worse by more than the baseline's tolerance fails. A gain larger
    than the tolerance, or dropped words alone up by more than it, is a plain warning."""
    same = ("model", "backend", "sources_sha256")
    if any(record[k] != baseline[k] for k in same) or silences(record) != silences(baseline):
        raise SystemExit(
            "A record is compared only with a baseline of the same model, backend, set and setting"
        )
    if "tolerance" not in baseline:
        raise SystemExit("The baseline has no tolerance: measure the noise first")
    tolerance = baseline["tolerance"]
    now, then = pooled(record["items"].values()), pooled(baseline["items"].values())
    lines = [
        f"words wrong {now:.2f}% against the baseline's {then:.2f}% (tolerance {tolerance:.2f})"
    ]
    failed = now - then > tolerance
    if failed:
        lines.append("REGRESSION: worse than the baseline by more than the tolerance")
    if then - now > tolerance:
        lines.append(
            "Warning: better than the baseline by more than the tolerance; look for a scoring slip"
        )
    dropped = pooled(record["items"].values(), "dropped") - pooled(
        baseline["items"].values(), "dropped"
    )
    if dropped > tolerance:
        lines.append("Warning: dropped words alone rose by more than the tolerance")
    return failed, lines


def beside(off: dict[str, Any], on: dict[str, Any]) -> list[str]:
    """Skip long silences off and on, side by side: words wrong, dropped and added."""
    same = ("model", "backend", "sources_sha256")
    if any(off[k] != on[k] for k in same) or (silences(off), silences(on)) != ("off", "on"):
        raise SystemExit("Side by side needs the same model, backend and set, off first, then on")
    lines = [f"{off['model']} on {off['backend']}: Skip long silences off | on"]
    for (name, a), (_name, b) in zip(
        collection_parts(list(off["items"].values())),
        collection_parts(list(on["items"].values())),
        strict=True,
    ):
        lines.append(
            f"{name}: words wrong {pooled(a):.2f} | {pooled(b):.2f}; "
            f"dropped {pooled(a, 'dropped'):.2f} | {pooled(b, 'dropped'):.2f}; "
            f"added {pooled(a, 'added'):.2f} | {pooled(b, 'added'):.2f}"
        )
    return lines


def command_line(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.accuracy_check")
    sub = parser.add_subparsers(dest="mode", required=True)
    take = sub.add_parser("measure")
    take.add_argument("--data", type=Path, required=True)
    take.add_argument("--model", required=True)
    take.add_argument("--backend", required=True, choices=("metal", "vulkan", "cpu"))
    take.add_argument("--out", type=Path, required=True)
    take.add_argument("--skip-long-silences", action="store_true")
    spread = sub.add_parser("noise")
    spread.add_argument("records", type=Path, nargs="+")
    base = sub.add_parser("baseline")
    base.add_argument("out", type=Path)
    base.add_argument("records", type=Path, nargs="+")
    show = sub.add_parser("summarize")
    show.add_argument("record", type=Path)
    show.add_argument("--against", type=Path)
    pair = sub.add_parser("beside")
    pair.add_argument("off", type=Path)
    pair.add_argument("on", type=Path)
    args = parser.parse_args(argv)
    if args.mode == "measure":
        if args.out.exists():
            raise SystemExit("The record exists already; nothing is overwritten")
        record = measure(
            args.data, args.model, args.backend, load_sources(), args.skip_long_silences
        )
        args.out.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print("\n".join(summary(record)))
        return 0
    if args.mode == "noise":
        print(json.dumps(noise([json.loads(p.read_text(encoding="utf-8")) for p in args.records])))
        return 0
    if args.mode == "baseline":
        if args.out.exists():
            raise SystemExit("The baseline exists already; nothing is overwritten")
        made = baseline_record([json.loads(p.read_text(encoding="utf-8")) for p in args.records])
        args.out.write_text(json.dumps(made, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({k: made[k] for k in ("noise", "tolerance", "runs_pooled")}))
        return 0
    if args.mode == "beside":
        off, on = (json.loads(p.read_text(encoding="utf-8")) for p in (args.off, args.on))
        print("\n".join(beside(off, on)))
        return 0
    record = json.loads(args.record.read_text(encoding="utf-8"))
    print("\n".join(summary(record)))
    if args.against is None:
        return 0
    failed, lines = compare(record, json.loads(args.against.read_text(encoding="utf-8")))
    print("\n".join(lines))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(command_line())

"""The language probe against the pinned engine program (ADR 0049), on the processor engine.

With no speech in the piece the engine detects nothing, though its JSON would still name
English; the probe must then give no language. Public speech gives English.
"""

import wave
from pathlib import Path

from dusty.engine.binaries import whisper_path
from dusty.engine.language import probe_language
from dusty.models import ModelRegistry, load_manifest
from dusty.runtime_paths import resolve_paths

REPO = Path(__file__).resolve().parents[2]


def _probe(piece: Path) -> str | None:
    places = resolve_paths(repo_root=REPO, frozen=False)
    registry = ModelRegistry(load_manifest(places.resources_dir / "models.json"), places.models_dir)
    return probe_language(
        whisper_path(places.bin_dir, "cpu"),
        registry.model_path("tiny"),
        registry.vad_path(),
        piece,
        threads=2,
        backend="cpu",
    )


def test_a_silent_piece_gives_no_language(tmp_path: Path) -> None:
    piece = tmp_path / "silence.wav"
    with wave.open(str(piece), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\0\0" * 16000 * 60)
    assert _probe(piece) is None


def test_public_speech_gives_english() -> None:
    assert _probe(REPO / "tests/fixtures/audio/formats/jfk.wav") == "en"

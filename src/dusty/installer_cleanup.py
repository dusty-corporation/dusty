"""Remove only recognized app-owned data, never arbitrary output directories."""

import json
import re
from pathlib import Path

from dusty.models import load_manifest
from dusty.runtime_paths import RuntimePaths
from dusty.work_area import canonical, cleanup_owned, linked, protected_paths

# A file an extension keeps in the data folder: one plain name, never a path.
# No trailing dot either: Windows drops it and would name another file.
EXTENSION_DATA_FILE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9_-])?")


def extension_data_files(root: Path) -> list[Path]:
    """Files the installed extension keeps at the top of the data folder.

    They are removed with Dusty's own files, with or without models. A name
    that is not one plain file name is ignored, so its file stays like any
    unknown file. An extension that cannot load names nothing.
    """
    from dusty import extensions

    try:
        names = list(extensions.active().data_files)
    except Exception:  # Its files are then unknown files, kept and reported.
        return []
    return [
        root / name
        for name in names
        if isinstance(name, str) and EXTENSION_DATA_FILE.fullmatch(name) is not None
    ]


def uninstall_allowed(paths: RuntimePaths) -> bool:
    """Inno must not remove registered payload inside a protected destination."""
    try:
        protected = protected_paths(paths.user_dir)
        if protected is None:
            return False
        if paths.install_dir is None:
            return True
        install = canonical(paths.install_dir)
        return not linked(paths.install_dir) and not any(
            p.is_relative_to(install) for p in protected
        )
    except (OSError, ValueError):
        return False


def _cleanup(paths: RuntimePaths, *, remove_models: bool) -> bool:
    """Return False if uncertain data was preserved; emit no paths or content."""
    root = paths.user_dir
    if not root.exists():
        return True
    protected: set[Path] = set()
    metadata = [root / "settings.json", root / "state/queue.json"]
    metadata += list(root.glob("settings.json.corrupt-*"))
    metadata += list((root / "state").glob("queue.json.corrupt-*"))

    def inspect(value: object, key: str = "") -> None:
        if isinstance(value, dict):
            for name, item in value.items():
                inspect(item, name)
        elif isinstance(value, list):
            for item in value:
                inspect(item, key)
        elif key in {"output_dir", "outputs", "source", "preserved_paths"} and isinstance(
            value, str
        ):
            protected.add(canonical(Path(value)))

    try:
        # Reparse points anywhere in the owned subtree make cleanup uncertain.
        if linked(root) or any(linked(p) for p in root.rglob("*")):
            return False
        for path in metadata:
            if path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or data.get("schema_version") != 1:
                        raise ValueError("Unknown protection schema")
                except ValueError:
                    if ".corrupt-" in path.name:
                        continue
                    return False
                inspect(data)
        owned_root = canonical(root)
        if any(p.is_relative_to(owned_root) for p in protected):
            return False
        candidates = list(metadata) + extension_data_files(root)
        candidates += [
            p for p in (root / "logs").glob("*") if re.fullmatch(r"dusty\.log(?:\.[1-5])?", p.name)
        ]
        from dusty.privacy.native_diagnostics import valid_capture

        diagnostic = root / "logs/native-diagnostic.jsonl"
        if not linked(diagnostic) and valid_capture(diagnostic):
            candidates.append(diagnostic)
        ownership_protection = protected_paths(root)
        for directory in (root / "work").glob("*"):
            if directory.is_dir():
                cleanup_owned(directory, protected=ownership_protection, work_root=root / "work")
        if remove_models:
            manifest = load_manifest(paths.resources_dir / "models.json")
            names = [m.file_name for m in manifest.models.values()] + [manifest.vad_file_name]
            candidates += [
                root / "models" / (name + suffix)
                for name in names
                for suffix in ("", ".part", ".lock")
            ]
        # Decide before deleting metadata: another attempt must retain protection.
        for path in candidates:
            resolved = canonical(path)
            if any(p.is_relative_to(resolved) for p in protected):
                return False
        for path in candidates:
            if path.is_file():
                path.unlink()
        # Only empty directories disappear. Unknown files and user outputs stay.
        directories = sorted(
            (p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True
        )
        for path in [*directories, root]:
            if path != root / "work" and path.is_relative_to(root / "work"):
                # Even an empty unmarked work folder is not proven app-owned.
                continue
            resolved = canonical(path)
            if any(p.is_relative_to(resolved) for p in protected):
                continue
            if not remove_models and (
                path == root / "models" or path.is_relative_to(root / "models")
            ):
                continue
            try:
                path.rmdir()
            except OSError:
                pass
        remaining = list(root.iterdir()) if root.exists() else []
        return not any(remove_models or p != root / "models" for p in remaining)
    except (OSError, ValueError, TypeError):
        return False


def cleanup(paths: RuntimePaths, *, remove_models: bool) -> bool:
    """Contain filesystem failures even during initial metadata discovery."""
    try:
        if not uninstall_allowed(paths):
            return False
        return _cleanup(paths, remove_models=remove_models)
    except (OSError, ValueError, TypeError):
        return False

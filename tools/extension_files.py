"""Resource files of installed extensions, for the app builds (docs/dev/extensions.md)."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from dusty.models.catalog import BundledNotice


@dataclass(frozen=True)
class BundledModel:
    """An extension model the app ships next to its catalog file."""

    model_id: str
    # Paths inside the resources folder, with forward slashes.
    path: str
    licenses: str
    size_bytes: int
    sha256: str
    notice: BundledNotice


def extension_catalogs() -> tuple[str, ...]:
    """Catalog file names of the extension models, in the resources folder."""
    from dusty import extensions

    return tuple(model.catalog for model in extensions.loaded().models)


def bundled_models(resources: Path) -> list[BundledModel]:
    """The extension models shipped in the app; none without extensions."""
    from dusty import extensions
    from dusty.models.catalog import load_extra

    found = []
    for model in extensions.loaded().models:
        if not (resources / model.catalog).is_file():
            continue
        item = load_extra(resources / model.catalog, model.id)
        if item.folder is None or item.notice is None:
            continue
        found.append(
            BundledModel(
                model_id=model.id,
                path=(PurePosixPath(model.catalog).parent / item.file_name).as_posix(),
                licenses=item.notice.licenses,
                size_bytes=item.size_bytes,
                sha256=item.sha256,
                notice=item.notice,
            )
        )
    return found


def extension_model_files(resources: Path) -> set[str]:
    """Model file names the extension catalogs list for download; never bundled."""
    bundled = {PurePosixPath(model.path).name for model in bundled_models(resources)}
    names: set[str] = set()
    for catalog in extension_catalogs():
        data = json.loads((resources / catalog).read_text(encoding="utf-8"))
        names.update(item["file_name"] for item in data["models"])
    return names - bundled


def shipped_licenses(model: BundledModel) -> str:
    """Where an app build puts a bundled model's license files, in its licenses folder."""
    return f"models/{model.model_id}"


def copy_bundled_models(source: Path, resources: Path, licenses: Path) -> None:
    """Put each bundled model in an app's resources and its license files in its licenses folder.

    ``source`` is the source tree's resources folder; resources may already hold it all.
    """
    for model in bundled_models(source):
        target = resources / model.path
        if target.resolve() != (source / model.path).resolve():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / model.path, target)
        shutil.copytree(
            source / model.licenses, licenses / shipped_licenses(model), dirs_exist_ok=True
        )


def bundled_model_findings(resources: Path, licenses: Path) -> list[str]:
    """Each bundled model is in an app's ``resources`` with its catalog size and SHA-256,
    and its license files are in the app's ``licenses``; a build without them is refused."""
    findings = [
        f"Extension model catalog is missing: {name}"
        for name in extension_catalogs()
        if not (resources / name).is_file()
    ]
    for model in bundled_models(resources):
        path = resources / model.path
        if not path.is_file():
            findings.append(f"Bundled model is missing: {model.path}")
            continue
        with path.open("rb") as stream:
            found_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != model.size_bytes or found_hash != model.sha256:
            findings.append(f"Bundled model differs from its catalog: {model.path}")
        shipped = licenses / shipped_licenses(model)
        if not shipped.is_dir() or not any(item.is_file() for item in shipped.rglob("*")):
            findings.append(f"Bundled model has no license files: {shipped_licenses(model)}")
    return findings

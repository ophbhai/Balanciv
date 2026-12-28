"""Locked model manifest loading and SHA-256 / commercial-licence verification."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

from balanciv.kernel.schemas import ModelManifestEntry

DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parents[2] / "models.lock.json"


class ManifestError(ValueError):
    """Raised when ``models.lock.json`` is missing, malformed, or fails validation."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_model_base_dir() -> Path:
    spec = importlib.util.find_spec("rapidocr_onnxruntime")
    if spec is not None and spec.submodule_search_locations:
        pkg_dir = Path(next(iter(spec.submodule_search_locations))).resolve()
        return pkg_dir.parent
    return DEFAULT_MANIFEST_PATH.parent


def load_manifest(manifest_path: str | Path | None = None) -> list[ModelManifestEntry]:
    """Load and parse ``models.lock.json`` into ``ModelManifestEntry`` records."""
    path = Path(manifest_path) if manifest_path is not None else DEFAULT_MANIFEST_PATH
    if not path.is_file():
        raise ManifestError(f"Model manifest not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"Could not parse model manifest {path}: {exc}") from exc

    models_raw = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models_raw, list) or not models_raw:
        raise ManifestError("Model manifest must contain a non-empty 'models' list.")

    entries: list[ModelManifestEntry] = []
    for item in models_raw:
        if not isinstance(item, dict):
            raise ManifestError("Each manifest model entry must be a JSON object.")
        try:
            entry = ModelManifestEntry(
                name=str(item["name"]),
                version=str(item["version"]),
                rel_path=str(item["rel_path"]),
                sha256=str(item["sha256"]).strip().lower(),
                size_bytes=int(item["size_bytes"]),
                licence=str(item["licence"]),
                commercial_ok=bool(item["commercial_ok"]),
                source_url=str(item.get("source_url", "")),
                notes=str(item.get("notes", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"Invalid manifest entry {item!r}: {exc}") from exc
        entries.append(entry)
    return entries


def verify_manifest_entry(
    entry: ModelManifestEntry,
    *,
    base_dir: str | Path | None = None,
) -> tuple[bool, str]:
    """Verify commercial eligibility, path safety, existence, size, and SHA-256."""
    if entry.commercial_ok is not True:
        return False, f"Model '{entry.name}' is not approved for commercial use ({entry.licence})."

    root = Path(base_dir).resolve() if base_dir is not None else _default_model_base_dir().resolve()
    target = (root / entry.rel_path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return False, f"Model '{entry.name}' path escapes base directory: {entry.rel_path!r}."

    if not target.is_file():
        return False, f"Model '{entry.name}' missing on disk: {target}."

    actual_size = target.stat().st_size
    if actual_size != entry.size_bytes:
        return (
            False,
            f"Model '{entry.name}' size mismatch: expected {entry.size_bytes}, got {actual_size}.",
        )

    actual_sha = _sha256_file(target)
    if actual_sha != entry.sha256.lower():
        return (
            False,
            f"Model '{entry.name}' SHA-256 mismatch: expected {entry.sha256}, got {actual_sha}.",
        )

    return True, "ok"


def verify_manifest(
    manifest_path: str | Path | None = None,
    *,
    base_dir: str | Path | None = None,
    name_prefix: str | None = None,
) -> list[tuple[ModelManifestEntry, bool, str]]:
    """Verify all (or prefix-filtered) entries in ``models.lock.json``."""
    entries = load_manifest(manifest_path)
    if name_prefix is not None:
        entries = [entry for entry in entries if entry.name.startswith(name_prefix)]
    return [(entry, *verify_manifest_entry(entry, base_dir=base_dir)) for entry in entries]

"""Image source hashes for the build resolver.

The content-addressed tag ``<image_id>-<version>-<contract>-<arch>-<sha12>`` and the
skip check both need the SOURCE hash of an ``extensions/images/<id>/<version>`` tree. A
Lambda has no checkout, so the asset staging writes ``runtime/_build/image_sources.json``
(``{ref: sha256}``) beside this module at synth; the image buildspec recomputes the same
hash from the same tree and refuses a mismatch, so the two can never silently diverge.

:func:`tree_source_hash` is the algorithm. ``layers/build_config/image_registry.py``
(``source_hash``) is its dependency-free twin for CodeBuild; a test pins them equal.

Pure Python: it reads files, like :mod:`.packages`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from .errors import ErrorCode, StateError

__all__ = [
    "BUNDLED_BUILD_DIR",
    "IMAGE_SOURCES_FILE",
    "ImageSourceIndex",
    "default_image_sources",
    "tree_source_hash",
]

BUNDLED_BUILD_DIR = "_build"
IMAGE_SOURCES_FILE = "image_sources.json"
_SKIP_PARTS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv"})
_SKIP_SUFFIXES = (".pyc", ".pyo")


def tree_source_hash(root: Path) -> str:
    """Hex SHA-256 over every file under ``root``: relative POSIX path, length and bytes.

    Caches (``__pycache__``, ``*.pyc``) are skipped so a synth checkout and the
    CodeBuild source bundle (which excludes them) hash alike.
    """
    if not root.is_dir():
        raise FileNotFoundError(f"image source tree not found: {root}")
    h = hashlib.sha256()
    for entry in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        rel = entry.relative_to(root)
        if not entry.is_file() or _SKIP_PARTS & set(rel.parts) or entry.suffix in _SKIP_SUFFIXES:
            continue
        data = entry.read_bytes()
        h.update(rel.as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    return h.hexdigest()


class ImageSourceIndex:
    """``ref`` → source hash, from the bundled index or a repository checkout."""

    def __init__(self, hashes: Mapping[str, str] | None = None, repo_root: Path | None = None):
        self._hashes = dict(hashes or {})
        self._repo_root = repo_root

    def source_hash(self, ref: str) -> str:
        if ref in self._hashes:
            return self._hashes[ref]
        if self._repo_root is not None and (self._repo_root / ref).is_dir():
            self._hashes[ref] = tree_source_hash(self._repo_root / ref)
            return self._hashes[ref]
        raise StateError(ErrorCode.NOT_FOUND, f"no source hash for image {ref}")


def default_image_sources() -> ImageSourceIndex:
    """The bundled ``_build/image_sources.json`` when present, else the repository tree."""
    bundled = Path(__file__).resolve().parent / BUNDLED_BUILD_DIR / IMAGE_SOURCES_FILE
    if bundled.is_file():
        return ImageSourceIndex(json.loads(bundled.read_text(encoding="utf-8")))
    for parent in Path(__file__).resolve().parents:
        if (parent / "extensions" / "images").is_dir():
            return ImageSourceIndex(repo_root=parent)
    raise StateError(ErrorCode.NOT_FOUND, "no image source index and no repository checkout")

"""A sha256 fingerprint over source files, for custom resource properties.

CloudFormation re-invokes a custom resource only when one of its properties changes. A
seed or a converge step whose properties are constant therefore deploys new code and
never runs it — a fix that lands, reports UPDATE_COMPLETE and does nothing. Several
resources in this repo already carry a fingerprint for that reason; this is the shared
implementation, so a new one does not have to re-derive the rules.

Two rules are load-bearing:

* **A missing input raises, at synth.** An empty walk hashes to a constant, which freezes
  the resource at one value — the exact failure the fingerprint exists to prevent, done
  silently.
* **``__pycache__`` and ``*.pyc`` are skipped**, so running the tests cannot change a
  fingerprint and a byte-identical checkout always hashes the same.

The digest covers each file's path RELATIVE TO THE REPO ROOT plus its bytes, so moving a
file changes the fingerprint (it is a different input), while cloning the repo elsewhere
does not.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

from repo_paths import REPO_ROOT

__all__ = ["fingerprint_files"]


def _walk(path: Path) -> list[Path]:
    """The files under ``path`` that count, sorted by their repo-relative path."""
    if path.is_file():
        return [path]
    if not path.is_dir():
        raise FileNotFoundError(
            f"Cannot fingerprint {path}: it does not exist. A custom resource whose "
            "fingerprint inputs are missing would never re-run, so a change to them "
            "would deploy inert."
        )
    files = sorted(
        (
            candidate
            for candidate in path.rglob("*")
            if candidate.is_file()
            and candidate.suffix != ".pyc"
            and "__pycache__" not in candidate.relative_to(path).parts
        ),
        key=lambda candidate: candidate.as_posix(),
    )
    if not files:
        raise FileNotFoundError(
            f"Cannot fingerprint {path}: it holds no files. An empty input hashes to a "
            "constant, which is the frozen custom resource this guard prevents."
        )
    return files


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:  # pragma: no cover - an input outside the repo
        return path.resolve().as_posix()


def fingerprint_files(*paths: Path | str, length: int = 16) -> str:
    """A sha256 hex digest over a sorted walk of ``paths`` (files or directories).

    Args:
        *paths: Files and/or directories to hash. At least one is required, and every
            one must exist.
        length: How many hex characters to return. The default is enough to make a
            collision between two revisions of the same files implausible, and short
            enough to read in a CloudFormation diff.

    Returns:
        The digest, truncated to ``length`` characters.

    Raises:
        ValueError: when no path is given.
        FileNotFoundError: when a path is missing, or a directory holds no files.
    """
    if not paths:
        raise ValueError("fingerprint_files needs at least one input path")
    digest = hashlib.sha256()
    walked: Iterable[Path] = sorted(
        (file for path in paths for file in _walk(Path(path))),
        key=_relative,
    )
    for file in walked:
        digest.update(_relative(file).encode("utf-8"))
        digest.update(file.read_bytes())
    return digest.hexdigest()[:length]

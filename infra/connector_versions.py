"""Which connector source versions a deploy builds.

``extensions/connectors/<type>/<MAJOR.MINOR.PATCH>/`` holds one connector version. The
newest ``limit`` of them become build targets in ``ConnectorBuildStack``, whose CodeBuild
job needs ``template.yaml``, ``release.yaml`` and ``src/`` in the version directory.

Two kinds of directory are handled before they reach CodeBuild, where they used to fail
about 20 minutes into a deploy and roll ``ConnectorBuildStack`` back:

* **Leftovers.** A version directory with no ``template.yaml`` is skipped with a warning.
  This is what a removed version leaves on a developer machine or a CI cache: git does
  not track empty directories, so a directory holding only ``__pycache__`` survives a
  checkout of the commit that deleted the version.
* **Broken versions.** A directory with ``template.yaml`` but without ``release.yaml`` or
  ``src/`` is a real version with missing files, so synth fails and names them.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

#: Files and directories the connector build job reads from a version directory.
MARKER = "template.yaml"
REQUIRED_FILES = ("template.yaml", "release.yaml")
REQUIRED_DIRS = ("src",)


class ConnectorVersionError(ValueError):
    """A connector version directory is missing files the build needs."""


def semver(name: str) -> tuple[int, int, int] | None:
    parts = name.split(".")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    return None


def discover(
    base: Path,
    limit: int,
    *,
    warn: Callable[[str], None] = print,
) -> list[str]:
    """The newest ``limit`` buildable versions under ``base``, newest first.

    Raises :class:`ConnectorVersionError` for a version that has ``template.yaml`` but
    lacks another required file, and warns about (and skips) a version directory with
    no ``template.yaml``.
    """
    if not base.is_dir():
        return []
    found: list[tuple[str, tuple[int, int, int]]] = []
    for path in base.iterdir():
        version = semver(path.name) if path.is_dir() else None
        if version is None:
            continue
        if not (path / MARKER).is_file():
            warn(
                f"⚠ Skipping connector version {base.name}/{path.name} ({path}): "
                f"no {MARKER} (a leftover directory from a removed version?). Delete it to "
                "silence this warning."
            )
            continue
        missing = [f for f in REQUIRED_FILES if not (path / f).is_file()]
        missing += [f"{d}/" for d in REQUIRED_DIRS if not (path / d).is_dir()]
        if missing:
            raise ConnectorVersionError(
                f"connector version {path} has {MARKER} but is missing {', '.join(missing)}; "
                "the connector build needs them. Add them, or remove the version directory."
            )
        found.append((path.name, version))
    found.sort(key=lambda item: item[1], reverse=True)
    return [name for name, _ in found[:limit]]

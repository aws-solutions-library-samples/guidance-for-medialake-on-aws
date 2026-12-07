"""image reproducibility lint, shared by CI and the build path.

CI's G19 gate and the modelctl image buildspec both call :func:`reproducibility_problems`,
so a Dockerfile the gate passed is the Dockerfile the build accepts. Standard library only:
it runs inside the image build before ``docker build``.

* every upstream ``FROM`` pins a digest; ``FROM ${BASE_IMAGE}`` is accepted when the
  version's declared in-repo ``build.base_image`` is itself reproducible;
* every ``pip install`` uses ``--require-hashes``;
* no ``apt``/``apt-get`` ``upgrade``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

__all__ = ["reproducibility_problems"]

#: ``extensions/images/<id>/<version>`` -> repository root.
_REPO_FROM_VERSION_DIR = 3


def _repo_root(version_dir: Path) -> Path:
    return version_dir.resolve().parents[_REPO_FROM_VERSION_DIR - 1]


_UPGRADE = re.compile(r"\bapt(?:-get)?\s+(?:-\S+\s+)*(?:dist-|full-)?upgrade\b")
_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b")


def _logical_lines(text: str) -> list[str]:
    """Commands with comments dropped and backslash continuations joined."""
    lines: list[str] = []
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            if current and not line:
                lines.append(current)
                current = ""
            continue
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        lines.append(current + line)
        current = ""
    if current:
        lines.append(current)
    return lines


_BASE_ARG = re.compile(r"^\$\{?BASE_IMAGE\}?$")


def _in_repo_base_problems(
    version_dir: Path, seen: frozenset[Path], repo_root: Path | None
) -> list[str]:
    """``FROM ${BASE_IMAGE}``: the declared in-repo base must itself be reproducible.

    The build passes ``BASE_IMAGE`` as the digest of the base version it just built
    (``build.base_image: <id>@<version>``), so the derived image is as reproducible as
    that base. An undeclared base, or one that is not reproducible, is a finding.
    """
    manifest = version_dir / "image-manifest.json"
    try:
        declared = json.loads(manifest.read_text(encoding="utf-8"))["build"].get(
            "base_image"
        )
    except Exception:  # noqa: BLE001 - G1 reports an unreadable manifest
        declared = None
    if not isinstance(declared, str) or "@" not in declared:
        return [
            "Dockerfile: FROM ${BASE_IMAGE} without build.base_image in image-manifest.json"
        ]
    image_id, _, version = declared.partition("@")
    base_dir = (
        (repo_root or _repo_root(version_dir))
        / "extensions"
        / "images"
        / image_id
        / version
    )
    if not base_dir.is_dir():
        return [
            f"Dockerfile: FROM ${{BASE_IMAGE}} names {declared}, which does not exist"
        ]
    if base_dir in seen:
        return [f"Dockerfile: base image cycle through {declared}"]
    return [
        f"base {declared}: {problem}"
        for problem in reproducibility_problems(
            base_dir, _seen=seen | {version_dir}, repo_root=repo_root
        )
    ]


def reproducibility_problems(
    version_dir: Path,
    *,
    repo_root: Path | None = None,
    _seen: frozenset[Path] = frozenset(),
) -> list[str]:
    """violations in an image version's Dockerfile and shell install scripts.

    A ``FROM ${BASE_IMAGE}`` line is accepted when the version's declared in-repo
    ``build.base_image`` is itself reproducible; its findings are reported here.
    """
    problems: list[str] = []
    dockerfile = version_dir / "Dockerfile"
    stages: set[str] = set()
    sources = [dockerfile, *sorted(version_dir.glob("*.sh"))]
    for source in sources:
        if not source.is_file():
            continue
        for line in _logical_lines(source.read_text(encoding="utf-8")):
            if source == dockerfile and line.upper().startswith("FROM "):
                parts = line.split()
                image = next((t for t in parts[1:] if not t.startswith("--")), "")
                if len(parts) >= 4 and parts[-2].upper() == "AS":
                    stages.add(parts[-1].lower())
                if _BASE_ARG.match(image):
                    problems.extend(
                        _in_repo_base_problems(version_dir, _seen, repo_root)
                    )
                    continue
                if (
                    image.lower() not in stages
                    and image != "scratch"
                    and "@sha256:" not in image
                ):
                    problems.append(
                        f"{source.name}: FROM {image} does not pin a digest"
                    )
                continue
            if line.startswith(("echo ", "printf ")):
                continue
            if _UPGRADE.search(line):
                problems.append(f"{source.name}: runs a package upgrade: {line[:80]}")
            for match in _PIP_INSTALL.finditer(line):
                command = re.split(r"&&|\|\||;", line[match.start() :])[0]
                if "--require-hashes" not in command:
                    problems.append(
                        f"{source.name}: pip install without --require-hashes: {command[:80]}"
                    )
    return problems


def main(argv: list[str] | None = None) -> int:
    """``image_lint.py <extensions/images/<id>/<version>>``: exit 1 on any finding."""
    import sys  # noqa: PLC0415

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: image_lint.py <image version directory>", file=sys.stderr)
        return 2
    version_dir = Path(args[0])
    problems = reproducibility_problems(version_dir, repo_root=Path.cwd())
    for problem in problems:
        print(f"R4.5: {version_dir}: {problem}")
    if not problems:
        print(f"R4.5: {version_dir}: reproducible")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

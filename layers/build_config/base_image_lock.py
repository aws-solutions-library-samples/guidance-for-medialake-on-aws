"""The base-image digest lock: which digest every external ``FROM`` is built on.

A Dockerfile under ``extensions/`` names its base by tag
(``FROM public.ecr.aws/lambda/python:3.13``). A tag moves: the same Dockerfile built
twice can sit on two different bases, and nothing in the source says which one an
image was built on. ``base-images.lock.json`` beside this module records, for every
external reference the tree uses, the digest the build must use::

    {"images": {"public.ecr.aws/lambda/python:3.13":
                {"digest": "sha256:<64 hex>", "resolved_at": "YYYY-MM-DD"}}}

The versioned Dockerfiles are immutable, so the lock does not rewrite them. The image
buildspec pulls ``<repo>@<digest>`` and tags it locally as the reference the
Dockerfile names (``materialize``); ``docker build`` (without ``--pull``) then
resolves ``FROM`` to that local image, and ``verify-built-on`` proves the built image's
layers start with the pinned base's. The pins also go into the image's source hash
(``write-pin-file``), so a lock refresh rebuilds every image whose base moved.

The lock is written by ``scripts/bump-base-images.py``, never by hand. Lint gate G20
runs :func:`check`.

Dependency-free pure Python (like ``image_registry``) so the buildspec can run it on a
bare CodeBuild image::

    python layers/build_config/base_image_lock.py pins <Dockerfile>
    python layers/build_config/base_image_lock.py write-pin-file <Dockerfile> <out> [--internal-base <uri>]
    python layers/build_config/base_image_lock.py materialize <Dockerfile> --platform linux/arm64
    python layers/build_config/base_image_lock.py verify-built-on <Dockerfile> <built-image>
    python layers/build_config/base_image_lock.py check [--repo-root <dir>]
    python layers/build_config/base_image_lock.py refs [--repo-root <dir>]

``materialize`` and ``verify-built-on`` run the docker CLI named by ``$DOCKER_BIN``
(default ``docker``).

"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "LOCK_FILE_NAME",
    "LOCK_PATH",
    "PIN_FILE_NAME",
    "FromLine",
    "LockError",
    "check",
    "dockerfiles",
    "final_ref",
    "load_lock",
    "parse_from_refs",
    "pin_file_text",
    "pins_for",
    "refs",
    "repo_of",
]

LOCK_FILE_NAME = "base-images.lock.json"
LOCK_PATH = Path(__file__).resolve().parent / LOCK_FILE_NAME
#: The hash namespaces an extra path by its file NAME, so the pin file always has
#: this name (in a per-image directory) and its hash slot never moves.
PIN_FILE_NAME = "base-image-pins.txt"

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_HEREDOC = re.compile(r"<<-?\s*[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?")
_SKIP_DIRS = frozenset({"node_modules", "__pycache__", ".venv", "venv", "build", "dist"})

#: FROM kinds. Only ``external`` references are locked.
EXTERNAL = "external"
ARG = "arg"
STAGE = "stage"
SCRATCH = "scratch"
DIGEST = "digest"


class LockError(Exception):
    """The lock is malformed, or a Dockerfile names a reference it does not hold."""


@dataclass(frozen=True)
class FromLine:
    """One ``FROM`` instruction: its reference, what kind it is, and its stage alias."""

    ref: str
    kind: str
    alias: str
    line: int


def _instructions(text: str) -> list[tuple[int, str]]:
    """``(line number, first line)`` of every instruction, skipping comments,
    continuation lines and heredoc bodies — so ``from PIL import …`` inside a
    ``RUN python -c "… \\`` continuation is never read as an instruction."""
    out: list[tuple[int, str]] = []
    continuing = False
    heredoc: str | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if heredoc is not None:
            if line == heredoc:
                heredoc = None
            continue
        if not line or line.startswith("#"):
            # Blank and comment lines inside a continued instruction do not end it.
            continue
        if not continuing:
            out.append((number, line))
            match = _HEREDOC.search(line)
            if match:
                heredoc = match.group(1)
        continuing = line.endswith("\\")
    return out


def parse_from_refs(dockerfile_text: str) -> list[FromLine]:
    """Every ``FROM`` instruction, in order, with ``--platform=…`` and ``AS <stage>``
    stripped and the reference classified."""
    out: list[FromLine] = []
    aliases: set[str] = set()
    for number, line in _instructions(dockerfile_text):
        tokens = line.split()
        if not tokens or tokens[0].upper() != "FROM":
            continue
        args = [t for t in tokens[1:] if not t.startswith("--")]
        if not args:
            raise LockError(f"line {number}: FROM without an image")
        ref = args[0]
        alias = ""
        if len(args) >= 3 and args[1].upper() == "AS":
            alias = args[2]
        if ref.lower() == "scratch":
            kind = SCRATCH
        elif "$" in ref:
            kind = ARG
        elif ref.lower() in aliases:
            kind = STAGE
        elif "@sha256:" in ref:
            kind = DIGEST
        else:
            kind = EXTERNAL
        out.append(FromLine(ref=ref, kind=kind, alias=alias, line=number))
        if alias:
            aliases.add(alias.lower())
    return out


def repo_of(ref: str) -> str:
    """``ref`` without its ``:tag`` (the last ``:`` after the last ``/``) or digest."""
    ref = ref.split("@", 1)[0]
    slash = ref.rfind("/")
    colon = ref.rfind(":")
    return ref[:colon] if colon > slash else ref


def load_lock(path: Path | None = None) -> dict[str, str]:
    """``{ref: digest}`` from the lock file, validated."""
    path = Path(path) if path else LOCK_PATH
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LockError(f"{path}: lock file not found") from exc
    except json.JSONDecodeError as exc:
        raise LockError(f"{path}: not valid JSON ({exc})") from exc
    images = doc.get("images") if isinstance(doc, dict) else None
    if not isinstance(images, dict):
        raise LockError(f'{path}: expected {{"images": {{<ref>: {{...}}}}}}')
    out: dict[str, str] = {}
    for ref, entry in images.items():
        digest = entry.get("digest") if isinstance(entry, dict) else None
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise LockError(f"{path}: {ref}: digest must be sha256: + 64 lowercase hex")
        resolved_at = entry.get("resolved_at")
        if not isinstance(resolved_at, str) or not _DATE.fullmatch(resolved_at):
            raise LockError(f"{path}: {ref}: resolved_at must be YYYY-MM-DD")
        out[ref] = digest
    return out


def _read(dockerfile: Path | str) -> list[FromLine]:
    return parse_from_refs(Path(dockerfile).read_text(encoding="utf-8"))


def pins_for(dockerfile: Path | str, lock: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """``[(ref, "<repo>@<digest>")]`` for the Dockerfile's external references,
    sorted and unique. A reference missing from the lock raises :class:`LockError`."""
    lock = load_lock() if lock is None else lock
    out: set[tuple[str, str]] = set()
    for f in _read(dockerfile):
        if f.kind != EXTERNAL:
            continue
        if f.ref not in lock:
            raise LockError(
                f"{dockerfile}:{f.line}: FROM {f.ref} is not in {LOCK_FILE_NAME}; "
                "run scripts/bump-base-images.py"
            )
        out.add((f.ref, f"{repo_of(f.ref)}@{lock[f.ref]}"))
    return sorted(out)


def final_ref(dockerfile: Path | str) -> str:
    """The external reference the final stage is built on (following stage aliases),
    or ``""`` when it is built on a build argument, ``scratch`` or a digest."""
    lines = _read(dockerfile)
    if not lines:
        return ""
    by_alias = {f.alias.lower(): f for f in lines if f.alias}
    current = lines[-1]
    seen: set[str] = set()
    while current.kind == STAGE and current.ref.lower() not in seen:
        seen.add(current.ref.lower())
        current = by_alias[current.ref.lower()]
    return current.ref if current.kind == EXTERNAL else ""


def pin_file_text(
    dockerfile: Path | str, internal_base: str = "", lock: dict[str, str] | None = None
) -> str:
    """The content hashed into an image's source hash: one ``<ref> <pinned>`` line
    per external base, plus ``internal-base <uri>`` when the image is built on an
    image this repository builds (its resolved digest-pinned URI)."""
    lines = [f"{ref} {pinned}" for ref, pinned in pins_for(dockerfile, lock)]
    if internal_base:
        lines.append(f"internal-base {internal_base}")
    return "".join(f"{line}\n" for line in lines)


def dockerfiles(repo_root: Path) -> list[Path]:
    """Every ``Dockerfile*`` under ``extensions/``, sorted."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(Path(repo_root) / "extensions"):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        for name in filenames:
            if name.startswith("Dockerfile") and not name.endswith(".dockerignore"):
                found.append(Path(dirpath) / name)
    return sorted(found)


def refs(repo_root: Path) -> list[str]:
    """The external references the tree's Dockerfiles use, sorted."""
    out: set[str] = set()
    for path in dockerfiles(repo_root):
        out.update(f.ref for f in _read(path) if f.kind == EXTERNAL)
    return sorted(out)


def check(repo_root: Path, lock_path: Path | None = None) -> list[tuple[Path, str]]:
    """``[(path, problem)]``: an external reference missing from the lock, a malformed
    lock, or a lock entry no Dockerfile uses. Empty means the lock and tree agree."""
    lock_path = (
        Path(lock_path)
        if lock_path
        else Path(repo_root) / "layers" / "build_config" / LOCK_FILE_NAME
    )
    try:
        lock = load_lock(lock_path)
    except LockError as exc:
        return [(lock_path, str(exc))]
    problems: list[tuple[Path, str]] = []
    used: set[str] = set()
    for path in dockerfiles(repo_root):
        try:
            lines = _read(path)
        except LockError as exc:
            problems.append((path, str(exc)))
            continue
        for f in lines:
            if f.kind != EXTERNAL:
                continue
            used.add(f.ref)
            if f.ref not in lock:
                problems.append(
                    (
                        path,
                        f"line {f.line}: FROM {f.ref} is not in {LOCK_FILE_NAME}; "
                        "run scripts/bump-base-images.py",
                    )
                )
    for ref in sorted(set(lock) - used):
        problems.append(
            (
                lock_path,
                f"{ref}: no Dockerfile under extensions/ uses it; run scripts/bump-base-images.py",
            )
        )
    return problems


# --- docker -----------------------------------------------------------------------


def _docker(*args: str) -> str:
    cmd = [os.environ.get("DOCKER_BIN", "docker"), *args]
    print("+ " + " ".join(cmd), file=sys.stderr, flush=True)
    done = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, check=False)
    if done.returncode != 0:
        raise LockError(f"{' '.join(cmd)} exited {done.returncode}")
    return done.stdout


def materialize(dockerfile: Path | str, platform: str) -> list[tuple[str, str]]:
    """Pull every pinned base and tag it as the reference the Dockerfile names."""
    pins = pins_for(dockerfile)
    for ref, pinned in pins:
        _docker("pull", "--platform", platform, pinned)
        _docker("tag", pinned, ref)
    return pins


def _layers(image: str) -> list[str]:
    out = _docker("image", "inspect", "-f", "{{json .RootFS.Layers}}", image).strip()
    try:
        layers = json.loads(out)
    except json.JSONDecodeError as exc:
        raise LockError(f"cannot read RootFS.Layers of {image}: {out!r}") from exc
    if not isinstance(layers, list) or not layers:
        raise LockError(f"{image} has no RootFS layers: {out!r}")
    return layers


def verify_built_on(dockerfile: Path | str, built_image: str) -> str:
    """Fail unless ``built_image``'s layers start with its pinned final base's layers.
    Returns the pinned base checked, or ``""`` when the final stage has no external
    base (built on a build argument, which the buildspec pins itself)."""
    base = final_ref(dockerfile)
    if not base:
        return ""
    pinned = dict(pins_for(dockerfile))[base]
    base_layers = _layers(pinned)
    built_layers = _layers(built_image)
    if built_layers[: len(base_layers)] != base_layers:
        raise LockError(
            f"{built_image} is not built on {pinned}: its first layers differ from the "
            "pinned base's (did docker build pull the tag instead of using the local pin?)"
        )
    return pinned


# --- CLI --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Base-image digest lock for extensions/ Dockerfiles.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pins", help="print '<ref> <repo>@<digest>' per external base")
    p.add_argument("dockerfile", type=Path)
    p = sub.add_parser("write-pin-file", help="write the hashed pin file")
    p.add_argument("dockerfile", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--internal-base", default="")
    p = sub.add_parser("materialize", help="pull each pinned base and tag it as its reference")
    p.add_argument("dockerfile", type=Path)
    p.add_argument("--platform", required=True)
    p = sub.add_parser("verify-built-on", help="fail unless the image sits on its pinned base")
    p.add_argument("dockerfile", type=Path)
    p.add_argument("built_image")
    p = sub.add_parser("check", help="the lock covers the tree exactly (gate G20)")
    p.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    p = sub.add_parser("refs", help="print the external references the tree uses")
    p.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    args = ap.parse_args(argv)

    try:
        if args.cmd == "pins":
            for ref, pinned in pins_for(args.dockerfile):
                print(f"{ref} {pinned}")
        elif args.cmd == "write-pin-file":
            args.out.parent.mkdir(parents=True, exist_ok=True)
            text = pin_file_text(args.dockerfile, args.internal_base)
            args.out.write_text(text, encoding="utf-8")
            sys.stdout.write(text)
        elif args.cmd == "materialize":
            pins = materialize(args.dockerfile, args.platform)
            print(f"materialized {len(pins)} pinned base(s) for {args.dockerfile}")
        elif args.cmd == "verify-built-on":
            pinned = verify_built_on(args.dockerfile, args.built_image)
            if pinned:
                print(f"{args.built_image} is built on {pinned}")
            else:
                print(f"{args.dockerfile}: final stage has no external base; nothing to verify")
        elif args.cmd == "check":
            problems = check(args.repo_root)
            for path, message in problems:
                print(f"{path}: {message}", file=sys.stderr)
            if problems:
                return 1
            print(f"{LOCK_FILE_NAME} covers every external FROM under extensions/")
        elif args.cmd == "refs":
            for ref in refs(args.repo_root):
                print(ref)
    except LockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

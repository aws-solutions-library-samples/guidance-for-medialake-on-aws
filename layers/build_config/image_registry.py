"""Derive the shared-image build set from the manifests — the registry that used to be a file.

``extensions/images/image-manifest.json`` listed which container base images get
built, in what order, for which platform. It was the same hand-maintained registry
shape ``node_registry`` removed for nodes, with the same failure class: the
list and the directories drift. Now an image version is in the build set iff
``extensions/images/<id>/<version>/image-manifest.json`` exists, and build order is
derived from ``build.base_image`` rather than from list position.

Dependency-free pure Python (like ``node_runtimes``) so the image buildspec can run
it from a bare CodeBuild image::

    python layers/build_config/image_registry.py --emit > /tmp/image-manifest.json

and CDK / tests can import :func:`derive_image_entries`.

Manifest shape (strict: unknown keys are an error)::

    {
      "image_id": "onnx-inference",          # == directory name (G5)
      "version": "1.0.0",                    # == version directory (G5)
      "name": "ONNX Inference",              # display name; README H1 (G7)
      "description": "...",                  # <= 200 chars (G7)
      "runtime": "python3.13",
      "build": {
        "dockerfile": "Dockerfile",          # relative to the version directory
        "platform": "linux/arm64",           # default linux/arm64
        "base_image": "onnx-runtime-base@1.0.0",   # optional; another image here
        "base_registries": ["<acct>.dkr.ecr.<region>.amazonaws.com"],  # optional
        "variants": [                        # optional: same source, other platforms
          {"platform": "linux/amd64", "image_id": "audio-stub-serving-x86"}
        ]
      }
    }

**Variants.** An image is identified downstream by ``image_id`` + ``version`` (SSM
``/pipeline-images/{id}/{version}/…``, the ECR tag, a model package's image ``ref``),
and a platform is part of what that identity denotes: the amd64 build of the audio
stub is a different artifact from the arm64 one. The old registry expressed that as
two entries sharing one ``source_path``. Here the source tree is declared once and
each extra platform names the id its build ships under, so the fact "one source,
two platforms" lives in one place and the directory == id rule still holds for the
artifact that owns the source.

Entry shape is what the buildspec's ``jq`` reads (the old registry's)::

    {"image_id", "version", "runtime", "platform", "dockerfile",
     "source_path" (repo-relative), "base_image"?, "base_registries"?}

merge of main 2026-09-21 — see tasks.md implementation notes).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ARCH_PLATFORMS",
    "DEFAULT_PLATFORM",
    "IMAGE_MANIFEST_SCHEMA",
    "SUPPORTED_PLATFORMS",
    "DerivationError",
    "ImageEntry",
    "ImageManifest",
    "content_addressed_tag",
    "derive_image_entries",
    "emit_image_manifest",
    "images_root",
    "parse_image_manifest",
    "single_image_entry",
    "source_hash",
]

DEFAULT_PLATFORM = "linux/arm64"
SUPPORTED_PLATFORMS = frozenset({"linux/arm64", "linux/amd64"})

_TOP_KEYS = frozenset({"image_id", "version", "name", "description", "runtime", "build"})

_PLATFORM_SCHEMA: dict[str, Any] = {"type": "string", "enum": sorted(SUPPORTED_PLATFORMS)}

#: JSON Schema for ``image-manifest.json`` — what :func:`parse_image_manifest` enforces,
#: written out for ``docs/api/image-manifest.schema.json`` (G11 keeps them equal). The
#: parser is the authority; this is its description, hand-kept because the module is
#: dependency-free and cannot lean on pydantic to emit one.
IMAGE_MANIFEST_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "ImageManifest",
    "description": (
        "One shared container image version: extensions/images/<image_id>/<version>/"
        "image-manifest.json. Directory names are the identity (G5); the build set and "
        "its order derive from these files (layers/build_config/image_registry.py)."
    ),
    "type": "object",
    "additionalProperties": False,
    "required": ["image_id", "version", "name", "description", "runtime", "build"],
    "properties": {
        "image_id": {"type": "string", "minLength": 1, "description": "== directory name"},
        "version": {"type": "string", "minLength": 1, "description": "== version directory"},
        "name": {"type": "string", "minLength": 1, "description": "Display name; README H1"},
        "description": {"type": "string", "minLength": 1, "description": "≤ 200 characters (G7)"},
        "runtime": {"type": "string", "minLength": 1, "description": "e.g. python3.13"},
        "build": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "dockerfile": {
                    "type": "string",
                    "default": "Dockerfile",
                    "description": "Bare filename inside the version directory",
                },
                "platform": {
                    **_PLATFORM_SCHEMA,
                    "default": DEFAULT_PLATFORM,
                    "description": "Docker platform this image is built for natively",
                },
                "base_image": {
                    "type": "string",
                    "pattern": "^[^@]+@[^@]+$",
                    "description": "<image_id>@<version> of another shared image built first",
                },
                "base_registries": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "description": "Foreign ECR registries the Dockerfile pulls FROM",
                },
                "variants": {
                    "type": "array",
                    "description": (
                        "Additional platforms built from this same source tree, each under "
                        "its own image_id (the ECR tag and SSM path carry id + version only)"
                    ),
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["platform", "image_id"],
                        "properties": {
                            "platform": _PLATFORM_SCHEMA,
                            "image_id": {"type": "string", "minLength": 1},
                        },
                    },
                },
            },
        },
    },
}
_BUILD_KEYS = frozenset({"dockerfile", "platform", "base_image", "base_registries", "variants"})
_VARIANT_KEYS = frozenset({"platform", "image_id"})


class DerivationError(ValueError):
    pass


def images_root(repo_root: Path | None = None) -> Path:
    root = repo_root or Path(__file__).resolve().parents[2]
    return root / "extensions" / "images"


@dataclass(frozen=True)
class ImageVariant:
    platform: str
    image_id: str


@dataclass(frozen=True)
class ImageManifest:
    """A strictly parsed ``image-manifest.json``."""

    image_id: str
    version: str
    name: str
    description: str
    runtime: str
    dockerfile: str = "Dockerfile"
    platform: str = DEFAULT_PLATFORM
    base_image: str | None = None
    base_registries: tuple[str, ...] = ()
    variants: tuple[ImageVariant, ...] = ()


@dataclass(frozen=True)
class ImageEntry:
    """One build: an image id at a version for one platform."""

    image_id: str
    version: str
    runtime: str
    platform: str
    dockerfile: str
    source_path: str  # repo-relative, as the buildspec expects
    base_image: str | None = None
    base_registries: tuple[str, ...] = field(default=())
    #: The artifact this build's source belongs to (== image_id except for variants).
    source_image_id: str = ""

    def as_registry_dict(self) -> dict[str, Any]:
        """The legacy registry entry shape: only keys with values, in the legacy order."""
        out: dict[str, Any] = {
            "image_id": self.image_id,
            "version": self.version,
            "runtime": self.runtime,
            "platform": self.platform,
            "dockerfile": self.dockerfile,
            "source_path": self.source_path,
        }
        if self.base_image:
            out["base_image"] = self.base_image
        if self.base_registries:
            out["base_registries"] = list(self.base_registries)
        return out


def _require_str(data: dict[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DerivationError(f"{where}: {key!r} must be a non-empty string")
    return value


def parse_image_manifest(data: Any, where: str = "image-manifest.json") -> ImageManifest:
    """Strict parse: every key known, every required key present and well-typed."""
    if not isinstance(data, dict):
        raise DerivationError(f"{where}: manifest must be a JSON object")
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise DerivationError(f"{where}: unknown key(s) {sorted(unknown)}")
    image_id = _require_str(data, "image_id", where)
    version = _require_str(data, "version", where)
    name = _require_str(data, "name", where)
    description = _require_str(data, "description", where)
    runtime = _require_str(data, "runtime", where)
    build = data.get("build")
    if build is None:
        raise DerivationError(f"{where}: an image must declare a build block")
    if not isinstance(build, dict):
        raise DerivationError(f"{where}: build must be a mapping")
    unknown = set(build) - _BUILD_KEYS
    if unknown:
        raise DerivationError(f"{where}: unknown build key(s) {sorted(unknown)}")
    dockerfile = build.get("dockerfile", "Dockerfile")
    if not isinstance(dockerfile, str) or not dockerfile or "/" in dockerfile.strip("/"):
        # The build context is the repo root and the Dockerfile is addressed inside
        # the version directory; a path would silently build a different tree.
        raise DerivationError(f"{where}: build.dockerfile must be a bare filename")
    platform = build.get("platform", DEFAULT_PLATFORM)
    if platform not in SUPPORTED_PLATFORMS:
        raise DerivationError(
            f"{where}: build.platform {platform!r} not in {sorted(SUPPORTED_PLATFORMS)}"
        )
    base_image = build.get("base_image")
    if base_image is not None:
        if not isinstance(base_image, str) or base_image.count("@") != 1:
            raise DerivationError(f"{where}: build.base_image must be '<image_id>@<version>'")
    registries = build.get("base_registries", [])
    if not isinstance(registries, list) or not all(isinstance(r, str) and r for r in registries):
        raise DerivationError(f"{where}: build.base_registries must be a list of registries")
    raw_variants = build.get("variants", [])
    if not isinstance(raw_variants, list):
        raise DerivationError(f"{where}: build.variants must be a list")
    variants: list[ImageVariant] = []
    seen_platforms = {platform}
    for i, v in enumerate(raw_variants):
        vw = f"{where}: build.variants[{i}]"
        if not isinstance(v, dict) or set(v) - _VARIANT_KEYS or set(_VARIANT_KEYS) - set(v):
            raise DerivationError(f"{vw}: must be {{platform, image_id}} exactly")
        vp, vid = v["platform"], v["image_id"]
        if vp not in SUPPORTED_PLATFORMS:
            raise DerivationError(f"{vw}: platform {vp!r} not in {sorted(SUPPORTED_PLATFORMS)}")
        if vp in seen_platforms:
            raise DerivationError(f"{vw}: platform {vp!r} declared twice")
        if not isinstance(vid, str) or not vid or vid == image_id:
            # The same id on two platforms would collide on the ECR tag and the SSM
            # path, which carry id + version only.
            raise DerivationError(f"{vw}: image_id must be a distinct non-empty id")
        seen_platforms.add(vp)
        variants.append(ImageVariant(platform=vp, image_id=vid))
    return ImageManifest(
        image_id=image_id,
        version=version,
        name=name,
        description=description,
        runtime=runtime,
        dockerfile=dockerfile,
        platform=platform,
        base_image=base_image,
        base_registries=tuple(registries),
        variants=tuple(variants),
    )


def _load_manifests(repo_root: Path) -> list[tuple[Path, ImageManifest]]:
    found: list[tuple[Path, ImageManifest]] = []
    root = images_root(repo_root)
    if not root.is_dir():
        return found
    for path in sorted(root.glob("*/*/image-manifest.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DerivationError(f"{path}: {exc}") from exc
        manifest = parse_image_manifest(data, str(path))
        version_dir = path.parent
        if manifest.image_id != version_dir.parent.name or manifest.version != version_dir.name:
            raise DerivationError(
                f"{path}: directory says {version_dir.parent.name}/{version_dir.name} but "
                f"manifest declares {manifest.image_id}/{manifest.version} (G5)"
            )
        if not (version_dir / manifest.dockerfile).is_file():
            raise DerivationError(f"{path}: build.dockerfile {manifest.dockerfile!r} not found")
        found.append((path, manifest))
    return found


def _entries_for(path: Path, m: ImageManifest, repo_root: Path) -> list[ImageEntry]:
    source_path = path.parent.relative_to(repo_root).as_posix()
    common = {
        "version": m.version,
        "runtime": m.runtime,
        "dockerfile": m.dockerfile,
        "source_path": source_path,
        "base_image": m.base_image,
        "base_registries": m.base_registries,
        "source_image_id": m.image_id,
    }
    entries = [ImageEntry(image_id=m.image_id, platform=m.platform, **common)]
    entries.extend(
        ImageEntry(image_id=v.image_id, platform=v.platform, **common) for v in m.variants
    )
    return entries


def derive_image_entries(repo_root: Path | None = None) -> list[ImageEntry]:
    """Every image build, bases before the images built FROM them.

    The buildspec resolves ``base_image`` against what it has built *so far*, so
    order is correctness, not presentation. The old registry left it to whoever
    edited the file; here it is a topological sort over ``base_image`` with path
    order as the tie-break, and a cycle or an unknown base is an error at derivation
    (synth / lint), not a missing-file error inside CodeBuild.
    """
    root = repo_root or Path(__file__).resolve().parents[2]
    all_entries: list[ImageEntry] = []
    for path, manifest in _load_manifests(root):
        all_entries.extend(_entries_for(path, manifest, root))

    # Identity is (image_id, version): a variant id must not collide with an artifact.
    by_key: dict[tuple[str, str], ImageEntry] = {}
    for e in all_entries:
        key = (e.image_id, e.version)
        if key in by_key:
            raise DerivationError(
                f"image {e.image_id}@{e.version} is declared twice "
                f"(by {by_key[key].source_image_id} and {e.source_image_id})"
            )
        by_key[key] = e

    # Every base must exist and share the dependent's platform (a cross-platform
    # FROM builds green and fails at every cold start with an exec-format error).
    for e in all_entries:
        if not e.base_image:
            continue
        base_id, _, base_ver = e.base_image.partition("@")
        base = by_key.get((base_id, base_ver))
        if base is None:
            raise DerivationError(
                f"image {e.image_id}@{e.version} declares base_image {e.base_image!r}, "
                "which is not a shipped image"
            )
        if base.platform != e.platform:
            raise DerivationError(
                f"image {e.image_id}@{e.version} is {e.platform} but its base_image "
                f"{e.base_image!r} is {base.platform}"
            )

    ordered: list[ImageEntry] = []
    placed: set[tuple[str, str]] = set()
    visiting: set[tuple[str, str]] = set()

    def visit(e: ImageEntry) -> None:
        key = (e.image_id, e.version)
        if key in placed:
            return
        if key in visiting:
            raise DerivationError(f"base_image cycle through {e.image_id}@{e.version}")
        visiting.add(key)
        if e.base_image:
            base_id, _, base_ver = e.base_image.partition("@")
            visit(by_key[(base_id, base_ver)])
        visiting.discard(key)
        placed.add(key)
        ordered.append(e)

    for e in all_entries:
        visit(e)
    return ordered


# ---------------------------------------------------------------------------
# Single-image mode
# ---------------------------------------------------------------------------
#
# The CI build (``--emit`` above, ``buildspec-pipeline-node-images.yml``) builds every
# image under ``{id}-{version}`` tags into ``pipeline-nodes``. The model-build state
# machine instead builds ONE image per run into the immutable ``modelctl-images``
# repository, under a content-addressed tag derived from the source hash, so a tag can
# never name two different builds. Both modes read the same manifests.

#: Manifest ``architecture`` (ModelPackage ``images[].architecture``) → Docker platform.
ARCH_PLATFORMS = {"amd64": "linux/amd64", "arm64": "linux/arm64"}
_SKIP_PARTS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv"})
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")


def source_hash(root: Path) -> str:
    """Hex SHA-256 over every file under ``root``: relative POSIX path, length and bytes.

    The twin of ``backend/src/models/runtime/image_sources.py::tree_source_hash`` (the
    build resolver's copy, staged at synth); a test pins the two equal, and the model
    image buildspec refuses a mismatch with the hash the resolver passed in.
    """
    if not root.is_dir():
        raise DerivationError(f"image source tree not found: {root}")
    h = hashlib.sha256()
    for entry in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        rel = entry.relative_to(root)
        if not entry.is_file() or _SKIP_PARTS & set(rel.parts) or entry.suffix in (".pyc", ".pyo"):
            continue
        data = entry.read_bytes()
        h.update(rel.as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    return h.hexdigest()


_COPY = re.compile(r"^(?:COPY|ADD)\s+(?P<args>.+)$", re.IGNORECASE)


def _dockerfile_lines(path: Path) -> list[str]:
    lines: list[str] = []
    current = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        lines.append(current + line)
        current = ""
    if current:
        lines.append(current)
    return lines


def external_copy_sources(entry: ImageEntry, repo_root: Path) -> list[str]:
    """Repo-relative paths a Dockerfile copies from outside its own version directory.

    A ``COPY --from=<stage>`` reads another build stage, not the repository, and is
    skipped. Every other source must exist in the repository, so the build source and the
    image's source hash can include it.
    """
    own = entry.source_path.rstrip("/") + "/"
    found: set[str] = set()
    for line in _dockerfile_lines(repo_root / entry.source_path / entry.dockerfile):
        m = _COPY.match(line)
        if not m:
            continue
        words = [w for w in m.group("args").split() if not w.startswith("--")]
        if any(w.startswith("--from") for w in m.group("args").split()):
            continue
        for src in words[:-1]:
            if src.startswith(own) or "$" in src:
                continue
            if not (repo_root / src).exists():
                raise DerivationError(
                    f"image {entry.image_id}@{entry.version} copies {src!r}, which does not exist"
                )
            found.add(src.rstrip("/"))
    return sorted(found)


def _path_hash(path: Path) -> str:
    if path.is_dir():
        return source_hash(path)
    h = hashlib.sha256()
    data = path.read_bytes()
    h.update(len(data).to_bytes(8, "big"))
    h.update(data)
    return h.hexdigest()


def effective_source_hash(
    entry: ImageEntry, repo_root: Path, entries: list[ImageEntry] | None = None
) -> str:
    """The image's source hash, covering its in-repo base chain and outside COPY sources.

    Equal to :func:`source_hash` of the version directory for a standalone image that
    copies only its own files, so those images keep their tags. Otherwise a change to the
    base's source, or to a file the Dockerfile copies from elsewhere, changes the hash and
    so the content-addressed tag.
    """
    own = source_hash(repo_root / entry.source_path)
    extras = external_copy_sources(entry, repo_root)
    if not entry.base_image and not extras:
        return own
    h = hashlib.sha256(b"medialake.image-source/v2\0" + own.encode())
    for rel in extras:
        h.update(f"\0copy\0{rel}\0{_path_hash(repo_root / rel)}".encode())
    if entry.base_image:
        base = _base_entry(
            entry, entries if entries is not None else derive_image_entries(repo_root)
        )
        h.update(f"\0base\0{entry.base_image}\0".encode())
        h.update(effective_source_hash(base, repo_root, entries).encode())
    return h.hexdigest()


def _base_entry(entry: ImageEntry, entries: list[ImageEntry]) -> ImageEntry:
    base_id, _, base_version = (entry.base_image or "").partition("@")
    base = next(
        (
            e
            for e in entries
            if e.image_id == base_id and e.version == base_version and e.platform == entry.platform
        ),
        None,
    )
    if base is None:
        raise DerivationError(
            f"image {entry.image_id}@{entry.version} declares base_image {entry.base_image!r}, "
            f"which has no {entry.platform} build"
        )
    return base


def base_chain(entry: ImageEntry, entries: list[ImageEntry]) -> list[ImageEntry]:
    """The in-repo bases ``entry`` builds FROM, outermost first (the build order)."""
    chain: list[ImageEntry] = []
    current = entry
    seen = {(entry.image_id, entry.version)}
    while current.base_image:
        current = _base_entry(current, entries)
        if (current.image_id, current.version) in seen:
            raise DerivationError(f"base_image cycle through {current.image_id}@{current.version}")
        seen.add((current.image_id, current.version))
        chain.append(current)
    return list(reversed(chain))


def content_addressed_tag(
    image_id: str, version: str, contract: str, arch: str, digest: str
) -> str:
    """``<image_id>-<version>-<contract>-<arch>-<sha12>`` (immutable in ``modelctl-images``)."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise DerivationError(f"source hash {digest!r} is not 64 lowercase hex characters")
    tag = f"{image_id}-{version}-{contract}-{arch}-{digest[:12]}"
    if not _TAG.match(tag):
        raise DerivationError(f"tag {tag!r} is not a valid ECR tag")
    return tag


def single_image_entry(
    image_id: str,
    version: str,
    *,
    contract: str,
    arch: str,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """The one build ``IMAGE_ID``/``IMAGE_VERSION`` names, with its source hash and tag.

    Refuses an image that is not shipped or an architecture the image is not built for.
    An image with an in-repo ``base_image`` lists its ``bases`` (outermost first), which
    the buildspec builds locally before it; only the named image is pushed.
    """
    if arch not in ARCH_PLATFORMS:
        raise DerivationError(f"architecture {arch!r} not in {sorted(ARCH_PLATFORMS)}")
    root = repo_root or Path(__file__).resolve().parents[2]
    entries = derive_image_entries(root)
    # A model package names the source tree (`extensions/images/<id>/<version>`); its build
    # for another platform may be a declared variant with its own build id.
    same = [
        e for e in entries if e.version == version and image_id in (e.image_id, e.source_image_id)
    ]
    entry = next((e for e in same if e.platform == ARCH_PLATFORMS[arch]), same[0] if same else None)
    if entry is None:
        raise DerivationError(f"image {image_id}@{version} is not shipped under extensions/images")
    if entry.platform != ARCH_PLATFORMS[arch]:
        raise DerivationError(
            f"image {image_id}@{version} is built for {entry.platform}, not {ARCH_PLATFORMS[arch]}"
        )
    digest = effective_source_hash(entry, root, entries)
    bases = base_chain(entry, entries)
    registries = sorted({r for e in [*bases, entry] for r in e.base_registries})
    return {
        **entry.as_registry_dict(),
        "bases": [b.as_registry_dict() for b in bases],
        "copy_sources": sorted(
            {src for e in [*bases, entry] for src in external_copy_sources(e, root)}
        ),
        **({"base_registries": registries} if registries else {}),
        "contract": contract,
        "arch": arch,
        "source_hash": digest,
        "tag": content_addressed_tag(image_id, version, contract, arch, digest),
    }


def emit_image_manifest(
    repo_root: Path | None = None, *, for_nodes: bool = False
) -> dict[str, Any]:
    """The legacy ``{"images": [...]}`` document, derived and build-ordered.

    ``for_nodes`` keeps only the images pipeline nodes build FROM (:func:`node_base_entries`).
    """
    entries = node_base_entries(repo_root) if for_nodes else derive_image_entries(repo_root)
    return {"images": [e.as_registry_dict() for e in entries]}


def node_base_entries(repo_root: Path | None = None) -> list[ImageEntry]:
    """The images a pipeline node names as ``base_image``, with their own base chains.

    The deploy-time node image build (``buildspec-pipeline-node-images.yml``) only has to
    produce what the node pass resolves. Model serving images (SAM, TEI, vLLM, diffusers,
    the audio serving images) are no node's base: a runtime install builds each one it
    needs through ``modelctl-build`` into ``modelctl-images``. Building them all
    here too pushed the x86 project past its 50-minute timeout on a cold deploy
    (test deployment, 2026-11-22). Build order is kept from :func:`derive_image_entries`.
    """
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    import node_registry

    root = repo_root or Path(__file__).resolve().parents[2]
    entries = derive_image_entries(root)
    by_key = {(e.image_id, e.version): e for e in entries}
    wanted: set[tuple[str, str]] = set()
    pending = [
        n.base_image
        for n in node_registry.derive_build_entries(root)
        if getattr(n, "base_image", None)
    ]
    while pending:
        image_id, _, version = pending.pop().partition("@")
        key = (image_id, version)
        if key in wanted:
            continue
        if key not in by_key:
            raise DerivationError(f"a node declares base_image {image_id}@{version}, not shipped")
        wanted.add(key)
        if by_key[key].base_image:
            pending.append(by_key[key].base_image)
    return [e for e in entries if (e.image_id, e.version) in wanted]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Derive the shared-image build manifest from image-manifest.json files."
    )
    ap.add_argument(
        "--emit", action="store_true", help="print the derived {images: [...]} document as JSON"
    )
    ap.add_argument(
        "--for-nodes",
        action="store_true",
        help="with --emit: only the images pipeline nodes build from, and their bases",
    )
    ap.add_argument("--repo-root", type=Path, default=None)
    ap.add_argument(
        "--single",
        action="store_true",
        help="print ONE image's entry with its source hash and content-addressed tag "
        "(--image-id, --image-version, --contract, --arch)",
    )
    ap.add_argument("--image-id")
    ap.add_argument("--image-version")
    ap.add_argument("--contract")
    ap.add_argument("--arch")
    args = ap.parse_args(argv)
    if args.single:
        missing = [
            f for f in ("image_id", "image_version", "contract", "arch") if not getattr(args, f)
        ]
        if missing:
            ap.error(f"--single needs {', '.join('--' + m.replace('_', '-') for m in missing)}")
        try:
            entry = single_image_entry(
                args.image_id,
                args.image_version,
                contract=args.contract,
                arch=args.arch,
                repo_root=args.repo_root,
            )
        except DerivationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        json.dump(entry, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    try:
        doc = emit_image_manifest(args.repo_root, for_nodes=args.for_nodes)
    except DerivationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.emit:
        json.dump(doc, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"{len(doc['images'])} image builds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

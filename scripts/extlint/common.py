"""Shared plumbing for the gates: findings, repo paths, and isolated model imports.

The backend's domains each claim the top-level package name ``domain`` (Lambda
unpacks every function flat at ``/var/task``), so ``templates`` and ``nodes``
cannot both be imported in one process the normal way. :func:`load_domain`
imports one, harvests the classes it needs, then evicts the ``domain`` modules so
the next domain can be imported cleanly. It is the same trick
``scripts/ci/backend-domain-tests.sh`` documents, done in-process.
"""

from __future__ import annotations

import importlib
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTENSIONS = REPO_ROOT / "extensions"
SHARED_UTILITIES = REPO_ROOT / "layers" / "shared-utilities" / "python"
BACKEND_SRC = REPO_ROOT / "backend" / "src"

#: The repository's auditable inception floor, from root commit
#: 39cdec86d50ca3f26da620771ab4c665dc336619. Keeping this in source makes G3
#: deterministic in shallow clones and source archives.
REPOSITORY_INCEPTION = date(2026, 5, 4)

#: The day this contract landed. A ``date_source: git-backfill`` record is only
#: legitimate for a version that predates it (G3).
CONTRACT_LANDED = date(2026, 9, 18)


@dataclass
class Finding:
    gate: str  # "G1" ...
    path: str  # repo-relative
    message: str

    def __str__(self) -> str:
        return f"[{self.gate}] {self.path}: {self.message}"


@dataclass
class GateResult:
    gate: str
    title: str
    checked: int = 0
    findings: list[Finding] = field(default_factory=list)
    #: One line of context printed beside the result — coverage, counts. Not a
    #: finding: a gate that passes can still have something worth saying.
    note: str = ""

    def add(self, path: Path | str, message: str) -> None:
        p = Path(path)
        rel = p.relative_to(REPO_ROOT).as_posix() if p.is_absolute() else str(path)
        self.findings.append(Finding(self.gate, rel, message))

    @property
    def ok(self) -> bool:
        return not self.findings


def rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def ensure_shared_utilities_on_path() -> None:
    if str(SHARED_UTILITIES) not in sys.path:
        sys.path.insert(0, str(SHARED_UTILITIES))


def load_domain(domain: str, *names: str) -> dict[str, Any]:
    """Import ``backend/src/<domain>/domain/<module>`` symbols in isolation.

    ``names`` are ``"module:Symbol"`` strings, e.g. ``"manifests:parse_source_manifest"``.
    """
    ensure_shared_utilities_on_path()
    src = BACKEND_SRC / domain
    evicted = {
        k: sys.modules.pop(k) for k in list(sys.modules) if k == "domain" or k.startswith("domain.")
    }
    sys.path.insert(0, str(src))
    try:
        out: dict[str, Any] = {}
        for spec in names:
            module, _, symbol = spec.partition(":")
            mod = importlib.import_module(f"domain.{module}")
            out[symbol] = getattr(mod, symbol)
        return out
    finally:
        sys.path.remove(str(src))
        for k in [k for k in sys.modules if k == "domain" or k.startswith("domain.")]:
            del sys.modules[k]
        sys.modules.update(evicted)


@lru_cache(maxsize=1)
def templates_models() -> dict[str, Any]:
    return load_domain(
        "templates",
        "manifests:parse_source_manifest",
        "manifests:build_source_manifest_schema",
    )


#: The generated JSON Schema of ``SpaceManifest``; the frontend sync step validates against it.
SPACE_MANIFEST_SCHEMA = EXTENSIONS / "spaces" / "space-manifest.schema.json"
#: The committed list of first-party Space ids.
SPACES_FIRST_PARTY = EXTENSIONS / "spaces" / "first-party.yaml"


@lru_cache(maxsize=1)
def space_manifest() -> dict[str, Any]:
    """``shared_utilities.space_manifest`` — the Space manifest model and its id rules."""
    ensure_shared_utilities_on_path()
    from shared_utilities import space_manifest as module  # noqa: PLC0415

    return {
        "SpaceManifest": module.SpaceManifest,
        "SPACE_ID_RE": module.SPACE_ID_RE,
    }


@lru_cache(maxsize=1)
def nodes_models() -> dict[str, Any]:
    return load_domain("nodes", "models:NodeVersionDefinition")


@lru_cache(maxsize=1)
def nodes_handles() -> dict[str, Any]:
    """The handle contract: kinds vocabulary, the model, and the types mirror."""
    return load_domain(
        "nodes",
        "handles:HandleKind",
        "handles:Handle",
        "handles:derived_types",
        "handles:handles_compatible",
        "handles:explain",
    )


@lru_cache(maxsize=1)
def nodes_blocks() -> dict[str, Any]:
    """The block contract: the model and its port derivation."""
    return load_domain("nodes", "blocks:Block", "blocks:derive_ports")


@lru_cache(maxsize=1)
def image_registry() -> Any:
    """``layers/build_config/image_registry.py`` — the images family's strict parser
    and build-set derivation, loaded by path (dependency-free, not a package)."""
    import importlib.util  # noqa: PLC0415

    path = REPO_ROOT / "layers" / "build_config" / "image_registry.py"
    spec = importlib.util.spec_from_file_location("_extlint_image_registry", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


#: The trusted runtime driver registry that G21 validates packages against.
DRIVER_REGISTRY = REPO_ROOT / "extensions" / "model-runtime-drivers" / "registry.yaml"


def _is_backend_models(module: Any) -> bool:
    target = (BACKEND_SRC / "models").resolve()
    return any(Path(p).resolve() == target for p in getattr(module, "__path__", []))


@lru_cache(maxsize=1)
def runtime_models() -> dict[str, Any]:
    """``backend/src/models/runtime`` — the ModelPackage parser and the driver registry.

    ``backend/src/models`` is a namespace package (it also holds the TypeScript Models
    Service), and other domains import a flat ``models`` module of their own, so neither
    ``sys.path`` order nor a plain import can be trusted to find it. The ``models``
    namespace is therefore resolved from ``backend/src`` explicitly (``PathFinder``) and
    ``models.runtime`` imported beneath it; a foreign ``models`` already in
    ``sys.modules`` is evicted for the import and restored after — the same isolation
    :func:`load_domain` does for ``domain``. ``backend/src`` never goes on ``sys.path``
    (its ``collections`` package would shadow the standard library).
    """
    import importlib.machinery  # noqa: PLC0415
    import importlib.util  # noqa: PLC0415

    ensure_shared_utilities_on_path()
    existing = sys.modules.get("models")
    foreign = existing is not None and not _is_backend_models(existing)
    evicted = (
        {
            k: sys.modules.pop(k)
            for k in list(sys.modules)
            if k == "models" or k.startswith("models.")
        }
        if foreign
        else {}
    )
    try:
        if "models" not in sys.modules:
            spec = importlib.machinery.PathFinder.find_spec("models", [str(BACKEND_SRC)])
            if spec is None:
                raise ImportError(f"no models package under {BACKEND_SRC}")
            sys.modules["models"] = importlib.util.module_from_spec(spec)
        manifest = importlib.import_module("models.runtime.manifest")
        registry = importlib.import_module("models.runtime.driver_registry")
        errors = importlib.import_module("models.runtime.errors")
        hf_catalog = importlib.import_module("models.runtime.hf_catalog")
        test_sets = importlib.import_module("models.runtime.test_sets")
        if not Path(manifest.__file__).resolve().is_relative_to(BACKEND_SRC):
            raise ImportError(f"models.runtime resolved outside backend/src: {manifest.__file__}")
        return {
            "parse_model_package": manifest.parse_model_package,
            "load_model_package": manifest.load_model_package,
            "build_model_package_schema": manifest.build_model_package_schema,
            "load_registry": registry.load_registry,
            "ManifestError": errors.ManifestError,
            "RuntimeModelError": errors.RuntimeModelError,
            "hf_catalog": hf_catalog,
            "test_sets": test_sets,
        }
    finally:
        if foreign:
            for k in [k for k in sys.modules if k == "models" or k.startswith("models.")]:
                del sys.modules[k]
            sys.modules.update(evicted)


@lru_cache(maxsize=1)
def base_image_lock() -> Any:
    """``layers/build_config/base_image_lock.py`` — the base-image digest lock's
    parser and ``check``, loaded by path (dependency-free, not a package)."""
    import importlib.util  # noqa: PLC0415

    path = REPO_ROOT / "layers" / "build_config" / "base_image_lock.py"
    spec = importlib.util.spec_from_file_location("_extlint_base_image_lock", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_yaml(path: Path) -> Any:
    import yaml  # local import: keep module import cheap

    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def pretty_validation_error(exc: Exception) -> str:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        parts = []
        for err in errors():
            loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
            if err.get("type") == "extra_forbidden":
                parts.append(f"unknown key {loc!r}")
            else:
                parts.append(f"{loc}: {err.get('msg')}")
        return "; ".join(parts)
    return str(exc)

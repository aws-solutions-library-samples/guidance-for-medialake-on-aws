"""Built-in ``ModelPackage`` lookup for the runtime API.

A placement preview and the install/upgrade that consumes it need the package manifest of
``(model_id, version)``: its variants, its driver references (``driver``, ``driver_version``,
``image_contract``, ``architectures``, ``config``) and its pins. This resolves built-in
packages only (``sourceKey = package:<model_id>#<variant>``); Hub imports come with their
own catalog.

:class:`PackageCatalog` is the port. :class:`DirectoryPackageCatalog` is its one
implementation over a ``<root>/<model_id>/<version>/manifest.yaml`` tree, and
:func:`default_packages_root` picks the root the same way the driver registry does:

* a copy bundled beside this module (``_packages/``, written by the Lambda asset staging
  in ``infra/constructs/compute/model_runtime_asset.py``) when present — a Lambda has no
  repository checkout;
* otherwise the repository's ``extensions/models`` (a checkout, CI and the tests).

Every manifest is validated by :func:`..manifest.load_model_package` against the trusted
driver registry on load, so an API request never sees an unvalidated package. The path
segments come from a request body, so both are checked against their closed shapes before
any file is touched (no traversal, no absolute path).

Pure Python: no AWS. It reads files, like the registry loader.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Protocol

import yaml

from .driver_registry import DriverRegistry
from .errors import ErrorCode, StateError
from .manifest import ValidatedModelPackage, load_model_package

__all__ = [
    "BUNDLED_PACKAGES_DIR",
    "MANIFEST_FILE",
    "PACKAGES_RELATIVE_PATH",
    "DirectoryPackageCatalog",
    "PackageCatalog",
    "default_packages_root",
    "load_for_source",
]

#: The repository tree of built-in packages.
PACKAGES_RELATIVE_PATH = Path("extensions/models")
#: Beside this module in a Lambda bundle; must match the asset staging.
BUNDLED_PACKAGES_DIR = "_packages"
MANIFEST_FILE = "manifest.yaml"

#: The same shapes the manifest schema enforces for ``metadata.model_id`` / ``version``.
_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9]*(?:[-.][a-z0-9]+)*$")
_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class PackageCatalog(Protocol):
    def load(self, model_id: str, version: str) -> ValidatedModelPackage:
        """The validated package; ``NOT_FOUND`` (:class:`StateError`) when it does not exist."""
        ...


def default_packages_root() -> Path:
    """The bundled ``_packages`` copy when present, else the repository's ``extensions/models``."""
    bundled = Path(__file__).resolve().parent / BUNDLED_PACKAGES_DIR
    if bundled.is_dir():
        return bundled
    for parent in Path(__file__).resolve().parents:
        candidate = parent / PACKAGES_RELATIVE_PATH
        if candidate.is_dir():
            return candidate
    raise StateError(
        ErrorCode.NOT_FOUND,
        f"no model packages: neither a bundled copy nor {PACKAGES_RELATIVE_PATH} was found",
    )


class DirectoryPackageCatalog:
    """``<root>/<model_id>/<version>/manifest.yaml``, validated against ``registry``."""

    def __init__(self, root: Path, registry: DriverRegistry) -> None:
        self._root = root
        self._registry = registry
        self._cache: dict[tuple[str, str], ValidatedModelPackage] = {}

    @property
    def root(self) -> Path:
        return self._root

    @property
    def registry(self) -> DriverRegistry:
        return self._registry

    def load(self, model_id: str, version: str) -> ValidatedModelPackage:
        if not _MODEL_ID.match(model_id) or not _VERSION.match(version):
            raise StateError(ErrorCode.NOT_FOUND, f"no package {model_id!r} at version {version!r}")
        key = (model_id, version)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path = self._root / model_id / version / MANIFEST_FILE
        if not path.is_file():
            raise StateError(ErrorCode.NOT_FOUND, f"no package {model_id}@{version}")
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        # A shipped manifest CI should have refused raises ManifestError with its codes.
        package = load_model_package(data, self._registry)
        meta = package.package.metadata
        if (meta.model_id, meta.version) != key:
            raise StateError(
                ErrorCode.NOT_FOUND,
                f"{model_id}/{version}/{MANIFEST_FILE} declares {meta.model_id}@{meta.version}",
            )
        self._cache[key] = package
        return package


def list_shipped_packages(catalog: DirectoryPackageCatalog) -> list[ValidatedModelPackage]:
    """The newest release of every real model package under the catalog's root.

    The echo stubs (source ``first-party``) test the runtime and are not models a person
    installs, so they are skipped, as is any directory that fails validation: one bad
    package never hides the others.
    """
    out: list[ValidatedModelPackage] = []
    for model_dir in sorted(p for p in catalog.root.iterdir() if p.is_dir()):
        versions = sorted(
            (v.name for v in model_dir.iterdir() if v.is_dir() and _VERSION.match(v.name)),
            key=lambda v: tuple(int(x) for x in v.split(".")),
        )
        if not versions:
            continue
        try:
            package = catalog.load(model_dir.name, versions[-1])
        except Exception:  # noqa: BLE001 - a package that does not load is not offered
            continue
        if package.package.metadata.source.type == "first-party":
            continue
        out.append(package)
    return out


def load_for_source(
    catalog: Any, table: Any, source_key: str, version: str
) -> ValidatedModelPackage:
    """The package a Version of ``source_key`` runs.

    ``package:<id>#<variant>`` is a shipped package, ``<id>@<version>``. ``hf:<repo>#<variant>``
    is the package generated from that commit's passing preflight, stored in the runtime table
    by the install or upgrade that consumed it, and validated again here on every load.
    """
    from .state.enums import SourceKind  # noqa: PLC0415
    from .state.identity import parse_source_key  # noqa: PLC0415

    kind, ident, _ = parse_source_key(source_key)
    if kind == SourceKind.PACKAGE:
        return catalog.load(ident, version)
    stored = table.get_hub_package(source_key, version)
    if stored is None:
        raise StateError(ErrorCode.NOT_FOUND, f"no generated package {source_key}@{version}")
    return load_model_package(stored.manifest, catalog.registry)

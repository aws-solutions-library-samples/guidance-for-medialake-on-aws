"""The reviewed Hub catalog, as the runtime functions read it.

``extensions/models/huggingface-catalog.yaml`` is bundled beside the package manifests
(``_packages/huggingface-catalog.yaml``), so the API and the preflight finalizer read the same
reviewed entries the pull request approved. :func:`entry_digest` is the "catalog revision" a
preflight is bound to.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from .hf_catalog import HuggingFaceCatalog, ImportModel, load_catalog
from .packages import default_packages_root
from .state.preflight import catalog_entry_digest

__all__ = ["CATALOG_FILE", "catalog", "entry_digest", "import_entry"]

CATALOG_FILE = "huggingface-catalog.yaml"


@lru_cache(maxsize=4)
def catalog(root: Path | None = None) -> HuggingFaceCatalog:
    return load_catalog((root or default_packages_root()) / CATALOG_FILE)


def import_entry(
    repo: str, variant: str = "default", *, root: Path | None = None
) -> ImportModel | None:
    """The reviewed ``import:`` entry for ``repo#variant``, or ``None`` (an admin import)."""
    for entry in catalog(root).import_:
        if entry.repo == repo and entry.variant == variant:
            return entry
    return None


def entry_digest(entry: ImportModel) -> str:
    data = entry.model_dump(mode="json", exclude_none=True)
    if not data.get("companions"):
        data.pop("companions", None)  # an entry without companions keeps its earlier digest
    return catalog_entry_digest(data)

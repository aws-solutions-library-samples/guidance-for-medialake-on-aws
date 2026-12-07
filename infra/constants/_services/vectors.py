"""Vector index plane constants — the synth-time view of the canonical declarations.

The vector plane's single source of truth is two dependency-free backend modules:

    backend/src/indexes/domain/taxonomy.py       vocabularies + metric translation
    backend/src/indexes/infra/vector_mappings.py naming + index bodies + declarations

Both are loaded **by file path** here, the same discipline the six OpenSearch schema
loaders in ``_services/opensearch.py`` follow, and for the same reason: the module CDK
reads at synth time must be the module the Lambdas import at runtime, or the
deploy-time index and the runtime document shape drift. Three separate incidents in
this repo trace to a bare index registration.

Why TWO modules rather than one:

``taxonomy.py`` and ``vector_mappings.py`` deliberately do not import each other.
Every module loaded by ``spec_from_file_location`` in this package executes with no
package context, so a sibling import (``from domain.taxonomy import ...``) raises
``ModuleNotFoundError`` at synth and takes ``cdk synth`` down with it. The split is
therefore load-bearing, not stylistic: ``vector_mappings.knn_index_body`` takes an
already-resolved ``space_type`` and **this module is the composition point** that
calls ``taxonomy.space_type_for`` and feeds the result in.

That composition is the one thing no unit test of either module alone can cover, so
it has a drift test: every taxonomy string appearing in the declarations must be a
live enum value (``infra/tests/.../test_vectors_constants.py``).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

# Reused rather than reimplemented: `taxonomy.py` defines StrEnum subclasses, and a
# class body executing under `spec_from_file_location` resolves its own module through
# `sys.modules[cls.__module__]` — which is absent for an unregistered module, killing
# the class body with `AttributeError: 'NoneType' object has no attribute '__dict__'`.
# `_exec_registered` is the fix, and it is subtle enough that a second copy of it here
# would be a liability. See its docstring for the full account.
from .opensearch import _exec_registered


def _load_indexes_module(*relative_parts: str, module_name: str) -> ModuleType:
    """Load one dependency-free module from ``backend/src/indexes`` by file path.

    Args:
        relative_parts: Path segments below ``backend/src/indexes`` (e.g.
            ``"domain", "taxonomy.py"``).
        module_name: Name to register the module under while it executes.

    Returns:
        The executed module.

    Raises:
        ImportError: The path does not resolve to a loadable module.
    """
    path = (
        Path(__file__).resolve().parents[3] / "backend" / "src" / "indexes" / Path(*relative_parts)
    )
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load vector plane module from {path}")
    module = importlib.util.module_from_spec(spec)
    _exec_registered(spec, module)
    return module


# Bound ONCE at import, like the OpenSearch loaders. These run while `constants` is
# being imported, so a failure here makes `constants` unimportable and breaks
# `cdk synth` outright rather than failing a test.
_taxonomy = _load_indexes_module("domain", "taxonomy.py", module_name="indexes_taxonomy")
_vector_mappings = _load_indexes_module(
    "infra", "vector_mappings.py", module_name="indexes_vector_mappings"
)


def _opensearch_declarations() -> tuple[dict[str, Any], ...]:
    return tuple(d for d in _vector_mappings.SYSTEM_VECTOR_INDEXES if d["backend"] == "opensearch")


def _s3_vector_declarations() -> tuple[dict[str, Any], ...]:
    return tuple(d for d in _vector_mappings.SYSTEM_VECTOR_INDEXES if d["backend"] == "s3_vector")


def _opensearch_index_entry(declaration: dict[str, Any]) -> dict[str, Any]:
    """One ``OpenSearchCategory.indices`` entry for an OpenSearch-backed declaration.

    Both aliases are attached **at creation**, not in a later step: the read alias is
    what every query resolves through and the write alias is what every indexer writes
    to, so an index that exists for even one deploy without them is an index nothing
    can address. This mirrors how the three search projections are registered.
    """
    ordinal = declaration["ordinal"]
    space_type = _taxonomy.space_type_for(declaration["geometry"]["similarity_metric"])
    return {
        "name": _vector_mappings.concrete_index(ordinal, declaration.get("revision", 1)),
        "body": _vector_mappings.knn_index_body(declaration, space_type=space_type),
        "aliases": [
            _vector_mappings.read_alias(ordinal),
            _vector_mappings.write_alias(ordinal),
        ],
    }


class Vectors:
    """Synth-time constants for the vector index plane."""

    #: FGAC category for the vector plane. Separate from ``search`` on purpose: the
    #: query path's role serves every search request, and creating or re-mapping a
    #: vector index is not something it should be able to do. ``search`` gets the read
    #: aliases only, via ``READ_ALIAS_PATTERN`` below.
    CATEGORY_VECTORS = "vectors"

    #: Every physical name in the plane starts here. The sweeper IAM, the FGAC
    #: patterns, and the cleanup backstop all key off this prefix, so a name outside
    #: it is invisible to all three.
    OPENSEARCH_INDEX_PATTERN = "vec-osm-*"

    #: Read aliases only — the pattern granted READ-ONLY to the ``search`` category.
    #: Narrower than ``vec-osm-*`` deliberately: it excludes the concrete revision
    #: indexes and the write aliases, so the query path cannot be pointed at a
    #: revision directly and bypass a cutover, and cannot write at all.
    READ_ALIAS_PATTERN = "vec-osm-*-read"

    #: ``create_index`` is included because the provisioner's category role is what
    #: creates these at deploy; ``manage`` covers the ``_meta`` convergence check's
    #: ``get_mapping``. Mirrors ``OpenSearch.DYNAMIC_INDEX_WRITE_ACTIONS``.
    ALLOWED_ACTIONS = ["create_index", "manage", "write", "read"]

    #: The full declaration set, both backends, in ordinal order.
    DECLARATIONS: tuple = _vector_mappings.SYSTEM_VECTOR_INDEXES

    #: The seed routes that front them.
    ROUTES: tuple = _vector_mappings.SYSTEM_VECTOR_ROUTES

    #: OpenSearch-backed declarations, expanded into provisioner ``indices`` entries.
    OPENSEARCH_INDICES: tuple = tuple(
        _opensearch_index_entry(d) for d in _opensearch_declarations()
    )

    #: S3-Vectors-backed declarations, expanded into the fields ``CfnIndex`` needs.
    #: ``distance_metric`` comes from ``taxonomy.s3_distance_for``, which — unlike the
    #: OpenSearch table — has no ``inner_product`` entry and raises for it. That is the
    #: intended behaviour: S3 Vectors supports cosine and euclidean only, and a
    #: declaration asking for anything else must fail at synth, not at deploy.
    S3_VECTOR_INDICES: tuple = tuple(
        {
            "construct_id": f"VectorIndex{d['ordinal']:04d}",
            "index_name": _vector_mappings.s3_index_name(d["ordinal"]),
            "dimension": d["geometry"]["dimension"],
            "distance_metric": _taxonomy.s3_distance_for(d["geometry"]["similarity_metric"]),
            "data_type": "float32",
            "slug": d["slug"],
        }
        for d in _s3_vector_declarations()
    )

    #: Ceiling reserved for system ordinals; ``allocate_ordinal`` adds it to the
    #: counter so a fresh table can never hand out an ordinal a declaration owns.
    SYSTEM_ORDINAL_CEILING = 100

    @staticmethod
    def index_body(declaration: dict[str, Any]) -> dict[str, Any]:
        """Compose the create-index body for one declaration.

        The composition ``knn_index_body`` cannot do itself — it has no access to
        ``space_type_for`` (see the module docstring).
        """
        space_type = _taxonomy.space_type_for(declaration["geometry"]["similarity_metric"])
        body: dict[str, Any] = _vector_mappings.knn_index_body(declaration, space_type=space_type)
        return body

    @staticmethod
    def index_record(declaration: dict[str, Any], *, bucket_name: str = "") -> dict[str, Any]:
        """A declaration expanded into a full registry record (seeder payload)."""
        record: dict[str, Any] = _vector_mappings.index_record(declaration, bucket_name=bucket_name)
        return record

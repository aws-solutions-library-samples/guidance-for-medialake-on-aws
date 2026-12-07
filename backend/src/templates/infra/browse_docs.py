"""Browse-doc projection — pure mapping, importable without an OpenSearch client.

Split out of ``infra.search_gateway`` because three runtimes produce
browse docs and only two of them carry the ``opensearch-client`` layer: the API
Lambda and the stream projector talk to the index, but the deploy-time catalog
seeder only *publishes* — its Publisher never upserts a doc, yet importing the
gateway module would import ``opensearchpy`` at module load and fail the seed at
deploy with an ImportError no unit test can see (the test venv has the package).

``search_gateway`` re-exports everything here, so the projector and the API keep
their existing imports.

"""

from __future__ import annotations

from typing import Any

from domain.errors import InvalidManifestError
from domain.lineage import ENTRY_ID_FIELD_BY_PLANE
from domain.partitions import scope_for_partition, tenant_from_pk
from domain.semver import Version

__all__ = [
    "_EXTERNAL_DOC_TYPES",
    "_PROJECTABLE_ENTITIES",
    "build_browse_doc",
    "doc_id",
    "version_sort_key",
]

_PROJECTABLE_ENTITIES = {"Package", "StandaloneResourceRoot", "InternalTemplate"}

_EXTERNAL_DOC_TYPES = {"package", "resource"}


def doc_id(doc: dict[str, Any]) -> str:
    """Stable OpenSearch document id for a browse doc, keyed by ``doc_type``.

    The *which field holds the id* half comes from ``ENTRY_ID_FIELD_BY_PLANE`` so that
    it is stated once; the id **format** stays local, because an index id and a
    DynamoDB key segment are two independent contracts and coupling them would mean
    changing one silently reshapes the other.
    """
    doc_type = str(doc.get("doc_type") or "")
    field = ENTRY_ID_FIELD_BY_PLANE.get(doc_type)
    if field is None:
        raise ValueError(f"unknown doc_type: {doc.get('doc_type')!r}")
    if doc_type == "internal_template":
        return f"internal_template:{doc.get('tenant_id', '')}:{doc[field]}"
    return f"{doc_type}:{doc[field]}"


def _availability(item: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    ta = item.get("tenant_availability") or {}
    mode = ta.get("mode", "all_tenants")
    ids = ta.get("tenant_ids", []) or []
    return mode, (ids if mode == "allow_tenants" else []), (ids if mode == "deny_tenants" else [])


def version_sort_key(version: str | None) -> str | None:
    """A lexicographically sortable key for a published version, or ``None``.

    Backs the catalog's ``version`` column sort. A raw version string is a
    ``keyword`` and sorts lexicographically, which puts ``1.10.0`` before
    ``1.9.0`` — so the projection carries this zero-padded shadow field
    (``00001.00010.00000``) and the sort clause reads it instead.

    **One parser**: the strict path is ``domain.semver.Version`` — the same
    grammar the publish gate enforces (core ``MAJOR.MINOR.PATCH`` only; a
    prerelease like ``1.0.0-rc1`` cannot be published at all), so the encoding
    here cannot disagree with the ordering the rest of the platform uses.
    Segments are clamped to the platform's documented 5-digit ceiling so an
    absurd component ties at the top rather than wrapping below smaller ones.

    A string the strict grammar rejects can only be legacy/hand-seeded data —
    the projection must not throw on it, so it degrades to a digits-only
    reading of each segment rather than dropping the doc from browse.

    ``None`` in, ``None`` out: an entry without a published version carries no
    key, and the sort clause sends the unversioned to the end via ``missing``.
    """
    if not version:
        return None
    try:
        parsed = Version.parse(str(version))
        segments = (parsed.major, parsed.minor, parsed.patch)
    except InvalidManifestError:
        segments = tuple(
            int("".join(c for c in chunk if c.isdigit()) or 0) for chunk in str(version).split(".")
        )
    return ".".join(f"{min(segment, 99999):05d}" for segment in segments)


def _search_text(item: dict[str, Any]) -> str:
    return f"{item.get('name', '')} {item.get('description', '')}".strip()


def build_browse_doc(item: dict[str, Any]) -> dict[str, Any] | None:
    """Map a canonical root item (with ``entity_type``) to its browse doc, or None.

    Shared by the DDB-stream projector and the publish pipeline so the read model
    is produced from one place. ``item`` is a plain dict (DynamoDB-deserialized or
    ``model_dump()`` of a root entity) carrying an ``entity_type`` discriminator.
    """
    entity_type = item.get("entity_type")

    if entity_type == "Package":
        mode, allow, deny = _availability(item)
        counts = item.get("resource_counts") or {}
        return {
            "doc_type": "package",
            "package_id": item.get("package_id"),
            "name": item.get("name", ""),
            "description": item.get("description", ""),
            "category": item.get("category", ""),
            "tags": item.get("tags") or [],
            "origin": item.get("origin", "external"),
            "publication_state": item.get("publication_state", "published"),
            "availability_state": item.get("availability_state", "active"),
            "tenant_availability_mode": mode,
            "allow_tenant_ids": allow,
            "deny_tenant_ids": deny,
            "latest_release_version": item.get("latest_release_version"),
            "version_sort": version_sort_key(item.get("latest_release_version")),
            # The `recent` sort's field and the Published column's cell. Roots
            # written before `latest_published_at` existed project no value —
            # the sort clause's `missing: _last` sends them to the end and the
            # cell renders the em-dash.
            "released_at": item.get("latest_released_at"),
            "resource_counts": counts,
            "resource_kinds": sorted(counts.keys()),
            # One field backs the `kind` facet across every doc type, so a
            # count can never disagree with the rows it counts.
            "kind": sorted(counts.keys()),
            "required_integrations": item.get("required_integrations") or [],
            # The variable half of "what will this ask me for". `required_integrations`
            # was already projected, so a listing could warn about a missing credential
            # and could not warn about a missing bucket name — the same omission the
            # package detail read had, one level up.
            "required_variables": item.get("required_variables") or [],
            "allowed_regions": item.get("allowed_regions") or [],
            "search_text": _search_text(item),
        }

    if entity_type == "StandaloneResourceRoot":
        mode, allow, deny = _availability(item)
        return {
            "doc_type": "resource",
            "standalone_resource_id": item.get("standalone_resource_id"),
            "name": item.get("name", ""),
            "resource_kind": item.get("kind"),
            "kind": [item["kind"]] if item.get("kind") else [],
            "description": item.get("description", ""),
            "category": item.get("category", ""),
            "tags": item.get("tags") or [],
            "origin": item.get("origin", "external"),
            # The browse gates filter on these. Omitted, a `term
            # publication_state == published` clause matches NOTHING and every
            # resource-plane doc vanishes from the primary listing — found live,
            # masked in the environment by the degraded fallback (which
            # evaluates the same gates in Python over the full records).
            "publication_state": item.get("publication_state", "published"),
            "availability_state": item.get("availability_state", "active"),
            "latest_release_version": item.get("latest_release_version"),
            "version_sort": version_sort_key(item.get("latest_release_version")),
            # Same contract as the package doc: absent on pre-field roots.
            "released_at": item.get("latest_released_at"),
            "tenant_availability_mode": mode,
            "allow_tenant_ids": allow,
            "deny_tenant_ids": deny,
            "allowed_regions": item.get("allowed_regions") or [],
            "required_integrations": item.get("required_integrations") or [],
            "required_variables": item.get("required_variables") or [],
            "search_text": _search_text(item),
        }

    if entity_type == "InternalTemplate":
        # Ownership comes from the partition, never from a stored field.
        # A raw DynamoDB item carries ``PK``; a ``model_dump()`` carries the
        # repository-stamped projection of it. Neither is independently writable.
        owner_tenant_id = item.get("owner_tenant_id") or tenant_from_pk(item.get("PK"))
        return {
            "doc_type": "internal_template",
            "template_id": item.get("template_id"),
            "name": item.get("name", ""),
            # ``domain`` stays on the doc as the entity's own field, but the facet
            # axis is ``kind`` — one spelling for the axis everywhere.
            "domain": item.get("domain"),
            "kind": [item["domain"]] if item.get("domain") else [],
            "category": item.get("category", ""),
            "tags": item.get("tags") or [],
            "origin": item.get("origin", "internal"),
            "scope": scope_for_partition(owner_tenant_id),
            "tenant_id": owner_tenant_id,
            "current_version": item.get("current_version"),
            "version_sort": version_sort_key(item.get("current_version")),
            "search_text": _search_text(item),
        }

    return None

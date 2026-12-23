"""The asset's global metadata: its source file's named values, as a view.

Technical and embedded values live on each file's tag rows (``named`` on the standard's META
row). The asset has no second copy: the asset read shows the source file's values as
namespaces marked with the file's id and version, read-only and unversioned. No pointer means
no global values.

Two reads:

* :func:`source_file_overlay`, merged into ``GET /assets/{id}/metadata``;
* :func:`read_representation_metadata`, behind
  ``GET /assets/{id}/representations/{repId}/metadata``.

Nothing here writes. A named value changes only when the worker re-stores the file's tags.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from domain.models import ComplianceStatus


def plain(value: Any) -> Any:
    """DynamoDB numbers as JSON numbers (a ``Decimal`` would serialise as a string)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def named_namespaces(metas: list[dict]) -> dict[str, dict]:
    """The named values of a file version's tag rows, merged per namespace.

    ``metas`` are the standard META rows of one file version (sorted by standard). Two
    standards that fill one namespace merge their keys; the first standard names it.
    Returns ``{namespace: {"value": {...}, "standard": str, "block_version": str | None}}``.
    """
    out: dict[str, dict] = {}
    for meta in metas:
        named = meta.get("named") or {}
        versions = meta.get("block_versions") or {}
        for namespace, fields in named.items():
            entry = out.setdefault(
                namespace,
                {
                    "value": {},
                    "standard": str(meta.get("standard") or ""),
                    "block_version": versions.get(namespace),
                },
            )
            entry["value"].update(plain(fields))
    return out


def source_file_overlay(repo, *, tenant_id: str, asset_id: str, core: dict) -> tuple[dict, list]:
    """``(metadata, namespaces)`` the source file adds to the asset's metadata read.

    ``metadata[namespace]`` is the value (field names as keys); each ``namespaces`` entry has
    the shape of an asset namespace entry, marked ``read_only`` and ``versioned: False`` and
    carrying the source file's id and version. Empty when the asset has no source file, the
    file is gone, or it has no tag rows.
    """
    rep_id = str(core.get("source_representation_id") or "")
    if not rep_id:
        return {}, []
    rep = repo.get_representation(tenant_id, asset_id, rep_id)
    version_id = str((rep or {}).get("current_version_id") or "")
    if rep is None or not version_id:
        return {}, []
    named = named_namespaces(
        repo.list_embedded_block_metas(tenant_id, asset_id, rep_id, version_id)
    )
    metadata: dict = {}
    namespaces: list[dict] = []
    for namespace in sorted(named):
        entry = named[namespace]
        metadata[namespace] = entry["value"]
        namespaces.append(
            {
                "namespace": namespace,
                "active_version": None,
                "version_count": 0,
                "candidate_version": None,
                "provenance": None,
                "updated_at": None,
                "compliance_status": ComplianceStatus.UNVALIDATED.value,
                "versioned": False,
                "read_only": True,
                "block_version": entry["block_version"],
                "source": {"representation_id": rep_id, "version_id": version_id},
            }
        )
    return metadata, namespaces


def read_representation_metadata(
    repo, *, tenant_id: str, asset_id: str, rep_id: str, version_id: str | None = None
) -> dict | None:
    """One file's named namespaces and its raw-tag counts per standard.

    Returns ``None`` for an unknown asset or file. A file with no tag rows answers with empty
    ``namespaces`` and ``tags``: that is a valid answer, not an error.
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        return None
    rep = repo.get_representation(tenant_id, asset_id, rep_id)
    if rep is None:
        return None
    version = str(version_id or rep.get("current_version_id") or "")
    metas = repo.list_embedded_block_metas(tenant_id, asset_id, rep_id, version) if version else []
    named = named_namespaces(metas)
    return {
        "asset_id": asset_id,
        "representation_id": rep_id,
        "version_id": version,
        "is_source_file": rep_id == str(core.get("source_representation_id") or ""),
        "namespaces": [
            {
                "namespace": namespace,
                "standard": named[namespace]["standard"],
                "block_version": named[namespace]["block_version"],
                "read_only": True,
                "value": named[namespace]["value"],
            }
            for namespace in sorted(named)
        ],
        "tags": [
            {
                "standard": str(meta.get("standard") or ""),
                "field_count": int(meta.get("field_count") or 0),
            }
            for meta in metas
        ],
    }

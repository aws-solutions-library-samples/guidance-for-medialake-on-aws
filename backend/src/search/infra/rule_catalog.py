"""The rule field catalog: exact-matchable fields per target, derived from the baselines.

Derived from the content-index baselines rather than listed by hand, so a field added to a
mapping is not silently missing and a removed one is not silently kept. A field is in the
catalog only when it is exact-matchable and not a system field:

* ``keyword``, integer, float, ``date`` and ``boolean`` fields, and ``text`` fields through
  their ``.keyword`` subfield (case-sensitive, 256 characters);
* never ``text`` without a keyword subfield, ``nested`` or ``flat_object`` (``representations``,
  ``metadata_fields``, ``external_ids``: percolator support is unproven), ``enabled: false`` or
  ``index: false`` fields;
* never index plumbing, access or legacy fields (``_EXCLUDED_*``): they are not facts about the
  content, and the access envelope must never be a rule input;
* never a field the target's document builder does not write (``_UNPOPULATED_FIELDS``).

The field id is the mapping path (``tags``), not the physical path (``tags.keyword``).
"""

from __future__ import annotations

from functools import cache
from typing import Any

from domain.rule_document import FieldType, RuleField, RuleFieldCatalog, RuleTarget
from infra.content_kinds import PROJECTION_ASSET, PROJECTION_ENTITY, baseline_properties

_PROJECTION: dict[RuleTarget, str] = {
    RuleTarget.ASSET: PROJECTION_ASSET,
    RuleTarget.ENTITY: PROJECTION_ENTITY,
}

#: ``collection_ids`` and ``access.*`` are excluded because collection membership is what a rule
#: feeds, not an input to it, and the access envelope is a security attribute.
_EXCLUDED_FIELDS = frozenset(
    {
        "tenant_id",
        "doc_id",
        "doc_seq",
        "rev",
        "indexed_at",
        "document_kind",
        "collection_ids",
    }
)
_EXCLUDED_PREFIXES = ("access.",)

#: Fields the baseline maps but the document builder of a target never writes, so a rule on one
#: matches nothing and is saved ``ready`` with no hit to warn about. For assets the builder is
#: ``assets.workers.index_assets.logic._build_index_document``; the media type of an asset is
#: its ``asset_type`` and its format is ``format``. ``tests/search/test_rule_catalog.py`` keeps
#: this list and the builder's fields in step.
_UNPOPULATED_FIELDS: dict[RuleTarget, frozenset[str]] = {
    RuleTarget.ASSET: frozenset(
        {"media_type", "media_format", "editorial_content_type", "schema_profiles"}
    ),
    RuleTarget.ENTITY: frozenset(),
}

_NUMERIC = {
    "integer": FieldType.INTEGER,
    "long": FieldType.INTEGER,
    "short": FieldType.INTEGER,
    "byte": FieldType.INTEGER,
    "float": FieldType.FLOAT,
    "double": FieldType.FLOAT,
    "half_float": FieldType.FLOAT,
}


def _field_for(field_id: str, mapping: dict[str, Any]) -> RuleField | None:
    if mapping.get("enabled") is False or mapping.get("index") is False:
        return None
    kind = mapping.get("type")
    if kind == "keyword":
        return RuleField(field_id, field_id, FieldType.KEYWORD)
    if kind == "text":
        sub = (mapping.get("fields") or {}).get("keyword")
        if sub and sub.get("type") == "keyword":
            return RuleField(field_id, f"{field_id}.keyword", FieldType.KEYWORD)
        return None
    if kind in _NUMERIC:
        return RuleField(field_id, field_id, _NUMERIC[kind])
    if kind == "date":
        return RuleField(field_id, field_id, FieldType.DATE)
    if kind == "boolean":
        return RuleField(field_id, field_id, FieldType.BOOLEAN)
    return None


def _walk(
    properties: dict[str, Any], prefix: str, out: dict[str, RuleField], skip: frozenset[str]
) -> None:
    for name, mapping in properties.items():
        field_id = f"{prefix}{name}"
        if (
            field_id in _EXCLUDED_FIELDS
            or field_id in skip
            or field_id.startswith(_EXCLUDED_PREFIXES)
        ):
            continue
        if mapping.get("type", "object") == "object" and "properties" in mapping:
            if mapping.get("enabled") is not False:
                _walk(mapping["properties"], f"{field_id}.", out, skip)
            continue
        field = _field_for(field_id, mapping)
        if field is not None:
            out[field_id] = field


@cache
def rule_catalog(target: RuleTarget) -> RuleFieldCatalog:
    """The catalog for ``target``."""
    fields: dict[str, RuleField] = {}
    _walk(baseline_properties(_PROJECTION[target]), "", fields, _UNPOPULATED_FIELDS[target])
    return RuleFieldCatalog(target=target, fields=dict(sorted(fields.items())))

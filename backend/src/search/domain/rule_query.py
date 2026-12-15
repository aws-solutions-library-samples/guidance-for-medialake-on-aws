"""Compile a validated rule document into an OpenSearch query body.

Pure and deterministic: the same document always yields the same body, so registration is
idempotent and a stored query can be compared with a freshly compiled one. The body is meant
to be stored in a percolator field; this module never touches OpenSearch.

``and`` -> ``bool.filter`` (no scoring), ``or`` -> ``bool.should`` with
``minimum_should_match: 1``, ``not`` -> ``bool.must_not``. Leaves target the catalog ``path``,
which is the ``.keyword`` subfield for text fields.
"""

from __future__ import annotations

from typing import Any

from domain.rule_document import (
    Clause,
    FieldType,
    GroupClause,
    GroupOp,
    LeafClause,
    LeafOp,
    RuleDocument,
)

#: Dates are absolute and parsed strictly: this refuses ``epoch_millis`` and ``now`` math at the
#: query layer too, should a value ever reach it without passing the validator.
DATE_FORMAT = "strict_date_optional_time"


def compile_rule(document: RuleDocument) -> dict[str, Any]:
    """The query body for ``document``."""
    return _compile(document.match)


def _compile(clause: Clause) -> dict[str, Any]:
    if isinstance(clause, LeafClause):
        return _leaf(clause)
    return _group(clause)


def _group(clause: GroupClause) -> dict[str, Any]:
    children = [_compile(c) for c in clause.clauses]
    if clause.op is GroupOp.AND:
        return {"bool": {"filter": children}}
    if clause.op is GroupOp.OR:
        return {"bool": {"should": children, "minimum_should_match": 1}}
    return {"bool": {"must_not": children}}


def _leaf(clause: LeafClause) -> dict[str, Any]:
    path = clause.field.path
    if clause.op is LeafOp.EXISTS:
        return {"exists": {"field": path}}
    if clause.op is LeafOp.IN:
        if len(clause.values) == 1:
            return {"term": {path: clause.values[0]}}
        return {"terms": {path: list(clause.values)}}
    body: dict[str, Any] = dict(clause.bounds)
    if clause.field.type is FieldType.DATE:
        body["format"] = DATE_FORMAT
    return {"range": {path: body}}

"""The rule document: what a collection rule says, and the validator that accepts it.

Collections stores a rule verbatim and never interprets it; Search owns the grammar. A rule is
a boolean tree over fields from the **rule field catalog** (``GET /search/rule-fields``), the
fields the content-index mappings declare as exactly matchable. A hidden or unmapped field is
rejected rather than ignored, because an ignored clause silently widens a rule.

.. code-block:: json

    {"schemaVersion": 1, "target": "asset",
     "match": {"op": "and", "clauses": [
        {"field": "media_type", "op": "in", "value": ["video", "audio"]},
        {"op": "not", "clause": {"field": "tags", "op": "in", "value": ["draft"]}},
        {"field": "created_at", "op": "range", "gte": "2026-01-01"}]}}

Dates are ABSOLUTE (``2026-01-01`` or an ISO-8601 timestamp with ``Z``/offset). Relative
``now`` math is not in the grammar: percolator support for it is unconfirmed, and a stored
query that silently changes meaning with the clock would also defeat re-registration.

Depth counts every node on a path, root included: ``and`` -> ``not`` -> leaf is depth 3. The
limits are checked while walking, so an over-deep tree is reported at the first node past the
limit instead of being traversed.

Pure: no I/O. The catalog is passed in, so this module never reads mappings.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

SCHEMA_VERSION = 1
MAX_DEPTH = 5
MAX_LEAF_CLAUSES = 20
#: A value list longer than this is almost certainly a mistake, and every value is a term the
#: percolator indexes. The keyword subfields stop indexing at 256 characters, so a longer
#: string could never match and is rejected for the same reason.
MAX_IN_VALUES = 100
MAX_STRING_LENGTH = 256


class RuleTarget(StrEnum):
    ASSET = "asset"
    ENTITY = "entity"


class FieldType(StrEnum):
    KEYWORD = "keyword"
    INTEGER = "integer"
    FLOAT = "float"
    DATE = "date"
    BOOLEAN = "boolean"


class LeafOp(StrEnum):
    IN = "in"
    RANGE = "range"
    EXISTS = "exists"


class GroupOp(StrEnum):
    AND = "and"
    OR = "or"
    NOT = "not"


#: Operators each field type supports. ``in`` on a float is excluded because exact float
#: equality is not a stable question to ask of a stored value.
OPERATORS_BY_TYPE: Mapping[FieldType, frozenset[LeafOp]] = {
    FieldType.KEYWORD: frozenset({LeafOp.IN, LeafOp.EXISTS}),
    FieldType.INTEGER: frozenset({LeafOp.IN, LeafOp.RANGE, LeafOp.EXISTS}),
    FieldType.FLOAT: frozenset({LeafOp.RANGE, LeafOp.EXISTS}),
    FieldType.DATE: frozenset({LeafOp.RANGE, LeafOp.EXISTS}),
    FieldType.BOOLEAN: frozenset({LeafOp.IN, LeafOp.EXISTS}),
}

RANGE_BOUNDS = ("gt", "gte", "lt", "lte")


@dataclass(frozen=True)
class RuleField:
    """One catalog entry. ``field_id`` is what a rule says; ``path`` is what a query targets."""

    field_id: str
    path: str
    type: FieldType

    @property
    def operators(self) -> frozenset[LeafOp]:
        return OPERATORS_BY_TYPE[self.type]


@dataclass(frozen=True)
class RuleFieldCatalog:
    target: RuleTarget
    fields: Mapping[str, RuleField]

    def get(self, field_id: str) -> RuleField | None:
        return self.fields.get(field_id)


class ViolationCode(StrEnum):
    UNSUPPORTED_SCHEMA_VERSION = "UNSUPPORTED_SCHEMA_VERSION"
    TARGET_MISMATCH = "TARGET_MISMATCH"
    MALFORMED = "MALFORMED"
    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    UNSUPPORTED_OPERATOR = "UNSUPPORTED_OPERATOR"
    INVALID_VALUE = "INVALID_VALUE"
    MAX_DEPTH_EXCEEDED = "MAX_DEPTH_EXCEEDED"
    TOO_MANY_CLAUSES = "TOO_MANY_CLAUSES"


@dataclass(frozen=True)
class RuleViolation:
    code: ViolationCode
    path: str
    message: str
    #: The field the violation names, when it names one (``UNKNOWN_FIELD``).
    field_id: str | None = None


class RuleDocumentError(Exception):
    """The document is not a valid rule. Carries every violation found, not just the first."""

    def __init__(self, violations: Sequence[RuleViolation]) -> None:
        self.violations: tuple[RuleViolation, ...] = tuple(violations)
        super().__init__(
            "; ".join(f"{v.path}: {v.code.value}: {v.message}" for v in self.violations)
        )


# --------------------------------------------------------------------------- validated model


@dataclass(frozen=True)
class LeafClause:
    field: RuleField
    op: LeafOp
    #: ``in``: the values.
    values: tuple[Any, ...] = ()
    #: ``range``: ``(("gte", v), ...)``.
    bounds: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True)
class GroupClause:
    op: GroupOp
    clauses: tuple[Clause, ...]


Clause = LeafClause | GroupClause


@dataclass(frozen=True)
class RuleDocument:
    target: RuleTarget
    match: Clause


# --------------------------------------------------------------------------- validation

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_date(value: Any) -> datetime | None:
    """An absolute date as a UTC instant, or ``None`` when ``value`` is not one."""
    if not isinstance(value, str):
        return None
    try:
        if _DATE_ONLY.match(value):
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=UTC)
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    # A timestamp without an offset would mean "UTC" to OpenSearch and "local" to a reader.
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    if _is_int(value):
        return True
    return isinstance(value, float) and value == value and abs(value) != float("inf")


def _scalar_error(field_type: FieldType, value: Any) -> str | None:
    """Why ``value`` is not a legal literal for ``field_type``, or ``None``."""
    if field_type is FieldType.KEYWORD:
        if not isinstance(value, str) or not value:
            return "must be a non-empty string"
        if len(value) > MAX_STRING_LENGTH:
            return f"must be at most {MAX_STRING_LENGTH} characters"
    elif field_type is FieldType.INTEGER:
        if not _is_int(value):
            return "must be an integer"
    elif field_type is FieldType.FLOAT:
        if not _is_number(value):
            return "must be a finite number"
    elif field_type is FieldType.BOOLEAN:
        if not isinstance(value, bool):
            return "must be true or false"
    elif field_type is FieldType.DATE and _parse_date(value) is None:
        return "must be an absolute date (YYYY-MM-DD) or an ISO-8601 timestamp with Z or an offset"
    return None


class _Walk:
    def __init__(self, catalog: RuleFieldCatalog) -> None:
        self.catalog = catalog
        self.violations: list[RuleViolation] = []
        self.leaves = 0

    def fail(
        self, code: ViolationCode, path: str, message: str, *, field_id: str | None = None
    ) -> None:
        self.violations.append(RuleViolation(code, path, message, field_id))

    def node(self, raw: Any, path: str, depth: int) -> Clause | None:
        if depth > MAX_DEPTH:
            self.fail(
                ViolationCode.MAX_DEPTH_EXCEEDED, path, f"nesting is deeper than {MAX_DEPTH} levels"
            )
            return None
        if not isinstance(raw, Mapping):
            self.fail(ViolationCode.MALFORMED, path, "a clause must be an object")
            return None
        op = raw.get("op")
        if op in {o.value for o in GroupOp}:
            return self.group(raw, GroupOp(op), path, depth)
        if op in {o.value for o in LeafOp}:
            return self.leaf(raw, LeafOp(op), path)
        self.fail(
            ViolationCode.MALFORMED,
            f"{path}.op",
            "op must be one of and, or, not, in, range, exists",
        )
        return None

    def group(self, raw: Mapping[str, Any], op: GroupOp, path: str, depth: int) -> Clause | None:
        key = "clause" if op is GroupOp.NOT else "clauses"
        extra = sorted(set(raw) - {"op", key})
        if extra:
            self.fail(ViolationCode.MALFORMED, path, f"unexpected keys for {op.value}: {extra}")
        if key not in raw:
            self.fail(ViolationCode.MALFORMED, path, f"{op.value} requires '{key}'")
            return None
        children_raw: Any = [raw[key]] if op is GroupOp.NOT else raw[key]
        if not isinstance(children_raw, list) or not children_raw:
            self.fail(ViolationCode.MALFORMED, f"{path}.{key}", "must be a non-empty array")
            return None
        children: list[Clause] = []
        for i, child_raw in enumerate(children_raw):
            child_path = f"{path}.{key}" if op is GroupOp.NOT else f"{path}.{key}[{i}]"
            child = self.node(child_raw, child_path, depth + 1)
            if child is not None:
                children.append(child)
        if extra or len(children) != len(children_raw):
            return None
        return GroupClause(op=op, clauses=tuple(children))

    def leaf(self, raw: Mapping[str, Any], op: LeafOp, path: str) -> Clause | None:
        self.leaves += 1
        if self.leaves == MAX_LEAF_CLAUSES + 1:
            self.fail(
                ViolationCode.TOO_MANY_CLAUSES,
                path,
                f"a rule may have at most {MAX_LEAF_CLAUSES} leaf clauses",
            )
        field_id = raw.get("field")
        if not isinstance(field_id, str) or not field_id:
            self.fail(ViolationCode.MALFORMED, f"{path}.field", "field must be a non-empty string")
            return None
        field = self.catalog.get(field_id)
        if field is None:
            self.fail(
                ViolationCode.UNKNOWN_FIELD,
                f"{path}.field",
                f"{field_id!r} is not a rule field for target {self.catalog.target.value}",
                field_id=field_id,
            )
            return None
        if op not in field.operators:
            allowed = sorted(o.value for o in field.operators)
            self.fail(
                ViolationCode.UNSUPPORTED_OPERATOR,
                f"{path}.op",
                f"{op.value!r} is not supported on {field.type.value} field {field_id!r}; "
                f"use one of {allowed}",
            )
            return None
        if op is LeafOp.EXISTS:
            return self._exists(raw, field, path)
        if op is LeafOp.IN:
            return self._in(raw, field, path)
        return self._range(raw, field, path)

    def _exists(self, raw: Mapping[str, Any], field: RuleField, path: str) -> Clause | None:
        extra = sorted(set(raw) - {"op", "field"})
        if extra:
            self.fail(ViolationCode.MALFORMED, path, f"exists takes no other keys: {extra}")
            return None
        return LeafClause(field=field, op=LeafOp.EXISTS)

    def _in(self, raw: Mapping[str, Any], field: RuleField, path: str) -> Clause | None:
        extra = sorted(set(raw) - {"op", "field", "value"})
        if extra:
            self.fail(ViolationCode.MALFORMED, path, f"in takes only 'value': {extra}")
            return None
        values = raw.get("value")
        if not isinstance(values, list) or not values:
            self.fail(ViolationCode.INVALID_VALUE, f"{path}.value", "must be a non-empty array")
            return None
        if len(values) > MAX_IN_VALUES:
            self.fail(
                ViolationCode.INVALID_VALUE,
                f"{path}.value",
                f"at most {MAX_IN_VALUES} values are allowed",
            )
            return None
        ok = True
        for i, v in enumerate(values):
            problem = _scalar_error(field.type, v)
            if problem:
                self.fail(ViolationCode.INVALID_VALUE, f"{path}.value[{i}]", problem)
                ok = False
        if not ok:
            return None
        # Order-preserving de-duplication: the same rule must compile to the same query.
        return LeafClause(field=field, op=LeafOp.IN, values=tuple(dict.fromkeys(values)))

    def _range(self, raw: Mapping[str, Any], field: RuleField, path: str) -> Clause | None:
        extra = sorted(set(raw) - {"op", "field", *RANGE_BOUNDS})
        if extra:
            self.fail(
                ViolationCode.MALFORMED, path, f"range takes only {list(RANGE_BOUNDS)}: {extra}"
            )
            return None
        present = [b for b in RANGE_BOUNDS if b in raw]
        if not present:
            self.fail(ViolationCode.MALFORMED, path, "range needs at least one of gt, gte, lt, lte")
            return None
        if ("gt" in raw and "gte" in raw) or ("lt" in raw and "lte" in raw):
            self.fail(
                ViolationCode.MALFORMED, path, "a range cannot set both gt and gte, or lt and lte"
            )
            return None
        ok = True
        for bound in present:
            problem = _scalar_error(field.type, raw[bound])
            if problem:
                self.fail(ViolationCode.INVALID_VALUE, f"{path}.{bound}", problem)
                ok = False
        if not ok:
            return None
        lower = next((b for b in ("gt", "gte") if b in raw), None)
        upper = next((b for b in ("lt", "lte") if b in raw), None)
        if lower and upper:
            lo, hi = raw[lower], raw[upper]
            if field.type is FieldType.DATE:
                lo, hi = _parse_date(lo), _parse_date(hi)
            strict = lower == "gt" or upper == "lt"
            if lo > hi or (strict and lo == hi):
                self.fail(
                    ViolationCode.INVALID_VALUE,
                    path,
                    "the range is empty: the lower bound is not below the upper bound",
                )
                return None
        return LeafClause(field=field, op=LeafOp.RANGE, bounds=tuple((b, raw[b]) for b in present))


def validate_rule_document(raw: Any, catalog: RuleFieldCatalog) -> RuleDocument:
    """Validate ``raw`` (a decoded JSON rule) against ``catalog``.

    ``catalog.target`` is the target the caller expects; a document naming another is refused
    so a rule cannot be registered against the wrong index family.

    Raises:
        RuleDocumentError: with every violation found.
    """
    if not isinstance(raw, Mapping):
        raise RuleDocumentError([RuleViolation(ViolationCode.MALFORMED, "$", "must be an object")])
    walk = _Walk(catalog)
    extra = sorted(set(raw) - {"schemaVersion", "target", "match"})
    if extra:
        walk.fail(ViolationCode.MALFORMED, "$", f"unexpected keys: {extra}")
    version = raw.get("schemaVersion")
    if not _is_int(version) or version != SCHEMA_VERSION:
        walk.fail(
            ViolationCode.UNSUPPORTED_SCHEMA_VERSION,
            "$.schemaVersion",
            f"schemaVersion must be {SCHEMA_VERSION}",
        )
    target = raw.get("target")
    if target != catalog.target.value:
        walk.fail(
            ViolationCode.TARGET_MISMATCH,
            "$.target",
            f"target must be {catalog.target.value!r}, got {target!r}",
        )
    match: Clause | None = None
    if "match" in raw:
        match = walk.node(raw["match"], "$.match", 1)
    else:
        walk.fail(ViolationCode.MALFORMED, "$", "match is required")
    if walk.violations or match is None:
        raise RuleDocumentError(walk.violations)
    return RuleDocument(target=catalog.target, match=match)

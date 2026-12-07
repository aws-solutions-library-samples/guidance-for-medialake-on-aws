"""Node manifest conditions: parse, evaluate, derive, fires.

One grammar serves ``required_when``, ``applies_when``, ``derived`` rules and an output
port's ``fires_when``::

    {"field": "modality", "equals": "text"}
    {"field": "modality", "in": ["video", "audio"]}
    {"all": [<condition>, <condition>, ...]}      # at least two
    {"any": [<condition>, <condition>, ...]}      # at least two
    {"not": <condition>}

The contract is ``contracts/node-conditions/condition.schema.json`` and its fixture table
``contracts/node-conditions/fixtures/cases.json``. The frontend evaluator
(``features/workflow-canvas/utils/nodeConditions.ts``) runs the same table, so the two
runtimes cannot drift apart.

Evaluation rules:

- ``field`` names a sibling parameter, with at most one sub-key (``model.kind``). The
  value read is the configuration's, else the parameter's manifest default.
- A missing value (no value, no default, a missing sub-key) equals nothing and is in
  nothing, so ``not`` of it is true. ``None`` is a value that equals no scalar.
- Comparison is strict and type-tagged, as in JavaScript: ``"1"`` is not ``1``, ``True``
  is not ``"true"`` and not ``1``, and ``1`` equals ``1.0``. Numbers compare as floats
  after normalising ``Decimal``, which DynamoDB returns for stored defaults.
- Depth at most 4, at most 16 leaves.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated, Any, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_serializer

__all__ = [
    "MAX_CONDITION_DEPTH",
    "MAX_CONDITION_LEAVES",
    "AllOf",
    "AnyOf",
    "Condition",
    "ConditionError",
    "ConditionField",
    "Derived",
    "DerivedRule",
    "FieldEquals",
    "FieldIn",
    "ModelCapability",
    "NotOf",
    "derive",
    "evaluate",
    "fires",
    "parse_condition",
    "parse_derived",
    "read_field",
]

MAX_CONDITION_DEPTH = 4
MAX_CONDITION_LEAVES = 16

_PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")

Scalar = Union[str, int, float, bool]  # noqa: UP007 — pydantic reads this at runtime


class ConditionError(ValueError):
    """A value is not a condition of the grammar (or a derived spec is malformed)."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class FieldEquals(_Frozen):
    field: str
    equals: Scalar


class FieldIn(_Frozen):
    field: str
    in_: list[Scalar] = Field(validation_alias="in", serialization_alias="in")

    @model_serializer(mode="wrap")
    def _dump(self, handler):
        """Always write ``in``: the seeder dumps without ``by_alias``."""
        data = handler(self)
        if "in_" in data:
            data["in"] = data.pop("in_")
        return data


class AllOf(_Frozen):
    all: list[Condition]


class AnyOf(_Frozen):
    any: list[Condition]


class NotOf(_Frozen):
    not_: Condition = Field(validation_alias="not", serialization_alias="not")

    @model_serializer(mode="wrap")
    def _dump(self, handler):
        """Always write ``not``: the seeder dumps without ``by_alias``."""
        data = handler(self)
        if "not_" in data:
            data["not"] = data.pop("not_")
        return data


Condition = Union[FieldEquals, FieldIn, AllOf, AnyOf, NotOf]  # noqa: UP007

for _model in (AllOf, AnyOf, NotOf):
    _model.model_rebuild()


# Parsing --------------------------------------------------------------------------


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool, Decimal))


def _scalar(value: Any) -> Scalar:
    return float(value) if isinstance(value, Decimal) else value


def _only_keys(raw: Mapping[str, Any], keys: set[str], where: str) -> None:
    extra = sorted(set(raw) - keys)
    if extra:
        raise ConditionError(f"{where}: unexpected key(s) {', '.join(extra)}")


def _parse(raw: Any, depth: int, counter: list[int], where: str) -> Condition:
    if depth > MAX_CONDITION_DEPTH:
        raise ConditionError(f"{where}: deeper than {MAX_CONDITION_DEPTH} levels")
    if isinstance(raw, BaseModel):
        raw = raw.model_dump()
    if not isinstance(raw, Mapping):
        raise ConditionError(f"{where}: a condition must be an object")

    if "field" in raw:
        field = raw["field"]
        if not isinstance(field, str) or not _PATH.match(field):
            raise ConditionError(f"{where}: field must be a name or name.key, got {field!r}")
        counter[0] += 1
        if counter[0] > MAX_CONDITION_LEAVES:
            raise ConditionError(f"{where}: more than {MAX_CONDITION_LEAVES} leaves")
        if "equals" in raw:
            _only_keys(raw, {"field", "equals"}, where)
            if not _is_scalar(raw["equals"]):
                raise ConditionError(f"{where}: equals must be a string, number or boolean")
            return FieldEquals(field=field, equals=_scalar(raw["equals"]))
        if "in" in raw:
            _only_keys(raw, {"field", "in"}, where)
            items = raw["in"]
            if not isinstance(items, list) or not items or not all(_is_scalar(v) for v in items):
                raise ConditionError(f"{where}: in must be a non-empty list of scalars")
            return FieldIn(field=field, in_=[_scalar(v) for v in items])
        raise ConditionError(f"{where}: a field condition needs equals or in")

    for op in ("all", "any"):
        if op in raw:
            _only_keys(raw, {op}, where)
            items = raw[op]
            if not isinstance(items, list) or len(items) < 2:
                raise ConditionError(f"{where}: {op} needs at least two conditions")
            parsed = [
                _parse(c, depth + 1, counter, f"{where}.{op}[{i}]") for i, c in enumerate(items)
            ]
            return AllOf(all=parsed) if op == "all" else AnyOf(any=parsed)

    if "not" in raw:
        _only_keys(raw, {"not"}, where)
        return NotOf(not_=_parse(raw["not"], depth + 1, counter, f"{where}.not"))

    raise ConditionError(f"{where}: expected field, all, any or not")


def parse_condition(raw: Any) -> Condition:
    """Validate a value as a condition; raise ``ConditionError`` when it is not one."""
    return _parse(raw, 1, [0], "condition")


def _validate(raw: Any) -> Condition:
    try:
        return parse_condition(raw)
    except ConditionError as exc:
        raise ValueError(str(exc)) from exc


#: A manifest field holding a condition, validated by the grammar's own rules.
ConditionField = Annotated[Condition, BeforeValidator(_validate)]


# Evaluation -----------------------------------------------------------------------

_MISSING = object()


def read_field(path: str, values: Mapping[str, Any], defaults: Mapping[str, Any]) -> Any:
    """The value a condition compares: the configuration's, else the manifest default.

    Returns a private sentinel for a missing value; ``evaluate`` treats it as equal to
    nothing.
    """
    head, _, sub = path.partition(".")
    if head in values:
        top = values[head]
    elif head in defaults:
        top = defaults[head]
    else:
        return _MISSING
    if not sub:
        return top
    if not isinstance(top, Mapping) or sub not in top:
        return _MISSING
    return top[sub]


def _same(actual: Any, expected: Any) -> bool:
    """Strict, type-tagged equality, matching JavaScript's ``===`` on JSON scalars."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual is expected
    numbers = (int, float, Decimal)
    if isinstance(actual, numbers) or isinstance(expected, numbers):
        return (
            isinstance(actual, numbers)
            and isinstance(expected, numbers)
            and float(actual) == float(expected)
        )
    if isinstance(actual, str) and isinstance(expected, str):
        return actual == expected
    return False


def evaluate(
    condition: Condition | Mapping[str, Any],
    values: Mapping[str, Any],
    defaults: Mapping[str, Any] | None = None,
) -> bool:
    """Whether a condition holds for these values, with the manifest defaults behind them."""
    if not isinstance(condition, (FieldEquals, FieldIn, AllOf, AnyOf, NotOf)):
        condition = parse_condition(condition)
    defaults = defaults or {}
    if isinstance(condition, AllOf):
        return all(evaluate(c, values, defaults) for c in condition.all)
    if isinstance(condition, AnyOf):
        return any(evaluate(c, values, defaults) for c in condition.any)
    if isinstance(condition, NotOf):
        return not evaluate(condition.not_, values, defaults)
    actual = read_field(condition.field, values, defaults)
    if actual is _MISSING:
        return False
    if isinstance(condition, FieldEquals):
        return _same(actual, condition.equals)
    return any(_same(actual, candidate) for candidate in condition.in_)


# Derived parameters ---------------------------------------------------------------


class DerivedRule(_Frozen):
    when: ConditionField
    value: Scalar
    reason: str = Field(min_length=1)


class _DerivedOtherwise(_Frozen):
    value: Scalar
    reason: str = Field(min_length=1)


class Derived(_Frozen):
    """A parameter whose value the platform computes from others (``derived``)."""

    rules: list[DerivedRule]
    otherwise: _DerivedOtherwise
    shown_under: str | None = Field(default=None, validation_alias="shown_under")


class ModelCapability(_Frozen):
    """A parameter fixed by a capability of the model another parameter selects."""

    field: str
    key: str


def parse_derived(raw: Any) -> Derived:
    """Validate a ``derived`` spec, in either casing; raise ``ConditionError`` when malformed."""
    if isinstance(raw, Derived):
        return raw
    if not isinstance(raw, Mapping):
        raise ConditionError("derived: must be an object")
    data = dict(raw)
    if "shownUnder" in data and "shown_under" not in data:
        data["shown_under"] = data.pop("shownUnder")
    try:
        return Derived.model_validate(data)
    except ValueError as exc:
        raise ConditionError(f"derived: {exc}") from exc


def derive(
    spec: Derived | Mapping[str, Any],
    values: Mapping[str, Any],
    defaults: Mapping[str, Any] | None = None,
) -> tuple[Scalar, str]:
    """The derived value and its reason: the first rule whose ``when`` holds, else ``otherwise``."""
    spec = parse_derived(spec)
    for rule in spec.rules:
        if evaluate(rule.when, values, defaults):
            return rule.value, rule.reason
    return spec.otherwise.value, spec.otherwise.reason


def fires(
    port: Mapping[str, Any],
    values: Mapping[str, Any],
    defaults: Mapping[str, Any] | None = None,
) -> bool:
    """Whether an output port can fire in this configuration. No rule: it always fires."""
    rule = port.get("fires_when", port.get("firesWhen"))
    if rule is None:
        return True
    return evaluate(rule, values, defaults)

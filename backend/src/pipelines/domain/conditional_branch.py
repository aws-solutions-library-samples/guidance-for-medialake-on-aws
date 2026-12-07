"""Canonical config contract for the ``conditional-branch`` pipeline node.

Handle-id conventions (CB-5/CB-7 must match exactly):
  - Branch output handle id:  ``branch_{rule.id}``
  - Default output handle id: ``default``

The ``default`` output is implicit — it is NOT a branch entry in
``ConditionalBranchConfig.branches``.  It maps to the static
``default`` output handle on the node.

Error codes (raised in domain.validation):
    PIPE_012 — mandatory ``default`` output handle has no outgoing edge
    PIPE_013 — duplicate branch label or duplicate branch id
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field

from shared_utilities.models import InternalModel

# ---------------------------------------------------------------------------
# Branch ID pattern — ^[a-z0-9_-]{1,57}$
# ---------------------------------------------------------------------------

_BRANCH_ID_RE = re.compile(r"^[a-z0-9_-]{1,57}$")


# ---------------------------------------------------------------------------
# Operator enum — exactly 13 values as per the CB-4 spec
# ---------------------------------------------------------------------------


class Operator(StrEnum):
    """Comparison operators available to branch rules.

    Exactly 13 operators are defined.  Operator/value compatibility is
    enforced at graph-validation time (PIPE_012/013 rules in
    ``domain.validation``):

    - ``value`` is REQUIRED unless operator is ``exists`` or ``notExists``.
    - Numeric operators (``gt``, ``gte``, ``lt``, ``lte``) require a numeric
      value or a value with ``value_type == "number"`` that is
      numeric-coercible.
    - ``regex`` operator's ``value`` must compile as a Python regex.
    - ``in`` operator's ``value`` must be a list.
    """

    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    EXISTS = "exists"
    NOT_EXISTS = "notExists"
    CONTAINS = "contains"
    STARTS_WITH = "startsWith"
    ENDS_WITH = "endsWith"
    IN = "in"
    REGEX = "regex"


# ---------------------------------------------------------------------------
# Operators that do NOT require a value
# ---------------------------------------------------------------------------

_VALUE_OPTIONAL_OPERATORS: frozenset[Operator] = frozenset({Operator.EXISTS, Operator.NOT_EXISTS})

# Numeric comparison operators — value must be numeric
_NUMERIC_OPERATORS: frozenset[Operator] = frozenset(
    {Operator.GT, Operator.GTE, Operator.LT, Operator.LTE}
)


# ---------------------------------------------------------------------------
# BranchRule
# ---------------------------------------------------------------------------


class BranchRule(InternalModel):
    """A single conditional branch definition.

    Attributes:
        id: Unique branch identifier within the node.  Used to derive the
            output handle name: ``branch_{id}``.  Pattern:
            ``^[a-z0-9_-]{1,57}$``.
        label: Human-readable branch name shown in the pipeline editor
            (1–64 chars).  Must be unique within a ``ConditionalBranchConfig``.
        field: Dot-path to the field on the pipeline execution context that
            this branch evaluates (e.g. ``"asset.status"``).  Must be
            non-empty.
        operator: The comparison operator to apply.
        value: The right-hand comparison value.  Optional only when
            ``operator`` is ``exists`` or ``notExists``.
        value_type: Optional type hint for ``value``.  Used by the evaluator
            (CB-5) to coerce string inputs from environment variables.
    """

    id: str = Field(..., pattern=r"^[a-z0-9_-]{1,57}$")
    label: str = Field(..., min_length=1, max_length=64)
    field: str = Field(..., min_length=1)
    operator: Operator
    value: Any = None
    value_type: Literal["string", "number", "boolean"] | None = None


# ---------------------------------------------------------------------------
# ConditionalBranchConfig
# ---------------------------------------------------------------------------


class ConditionalBranchConfig(InternalModel):
    """Configuration for a ``conditional-branch`` node.

    Stored inside ``NodeConfig.configuration`` and serialised to/from
    DynamoDB as part of the pipeline JSON.

    Attributes:
        branches: Ordered list of branch rules evaluated top-to-bottom at
            runtime.  Must have between 1 and 20 entries (inclusive).  The
            ``default`` output handle is implicit and NOT represented here.

    Graph-validation rules (enforced in ``domain.validation.validate_graph``):
        PIPE_012 — the node's ``default`` output handle MUST have at least
                   one connected outgoing edge (``source_handle == "default"``).
        PIPE_012 — every defined branch (``branch_{rule.id}``) MUST also
                   have at least one connected outgoing edge.
        PIPE_013 — duplicate branch labels within a node are rejected.
        PIPE_013 — duplicate branch ids within a node are rejected.
    """

    branches: list[BranchRule] = Field(..., min_length=1, max_length=20)

"""Canonical OpenSearch schema for the model invocations fast tier.

Thin by design. The mapping is not a per-domain decision: the document indexed is
``InvocationFact.as_row()``, the same projection that feeds the cold export, so the
mapping is a restatement of the conformed contract and lives once in
``shared_utilities.invocation_index``.

What is genuinely Models knowledge is here: the stream's NAME, and the lifecycle label.
Everything else — the strict mapping, the template, the ISM policy — is derived.

A copy per domain would mean the contract's shape is asserted in as many places as there
are surfaces, and they would drift: a domain that gained a usage field would map it in
one file and not the others, so the same query would aggregate correctly on one page and
silently return nothing on the next.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.invocation_index import (
    InvocationStreamNames,
    invocation_index_mapping,
    invocation_index_template_body,
    invocation_ism_policy_body,
)

__all__ = [
    "INVOCATIONS_INITIAL_INDEX",
    "INVOCATIONS_ISM_POLICY",
    "INVOCATIONS_MAPPING",
    "INVOCATIONS_PATTERN",
    "INVOCATIONS_READ_ALIAS",
    "INVOCATIONS_TEMPLATE",
    "INVOCATIONS_WRITE_ALIAS",
    "invocations_index_template_body",
    "invocations_ism_policy_body",
]

#: The one domain-specific input. Every stream name derives from it, so they cannot
#: disagree — five hand-written constants is five chances for the write alias in the
#: index settings to name a different stream than the ISM policy rolls over, which fails
#: as "ISM cannot resolve a rollover target" and mentions neither name.
STREAM = InvocationStreamNames(prefix="ml-model-invocations")

INVOCATIONS_INITIAL_INDEX = STREAM.initial_index
INVOCATIONS_PATTERN = STREAM.pattern
INVOCATIONS_WRITE_ALIAS = STREAM.write_alias
INVOCATIONS_READ_ALIAS = STREAM.read_alias
INVOCATIONS_TEMPLATE = STREAM.template
INVOCATIONS_ISM_POLICY = STREAM.ism_policy()

INVOCATIONS_MAPPING: dict[str, Any] = invocation_index_mapping(STREAM)


def invocations_index_template_body(*, priority: int = 200) -> dict[str, Any]:
    """Composable template, so no creation path can produce a dynamic mapping."""
    return invocation_index_template_body(STREAM, priority=priority)


def invocations_ism_policy_body(*, hot_days: int, total_days: int) -> dict[str, Any]:
    """Lifecycle for the model invocations stream, with durations from config."""
    return invocation_ism_policy_body(
        STREAM, hot_days=hot_days, total_days=total_days, label="Model invocation"
    )

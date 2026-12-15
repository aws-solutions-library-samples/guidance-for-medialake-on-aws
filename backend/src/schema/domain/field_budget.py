"""The per-tenant content-index field budget.

Each tenant has one physical index per family, capped at
``index.mapping.total_fields.limit = 12000``. The family's baseline and the seeded system
blocks take a fixed reserve; what is left is what one tenant's own blocks may add. A publish
that would push the tenant past it is refused (``SCHEMA-067``) instead of becoming active and
then being refused by the index, where the paths would stay unqueryable with only an alarm to
say so.

Counted with the same total-fields counter the reconciler and OpenSearch use
(``shared_utilities.content_mapping``), over every non-draft major's merged mapping, because
a content index only grows. Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from shared_utilities.content_mapping import FAMILY_BY_KIND, Family, derivation_from_mapping

__all__ = [
    "BASELINE_RESERVE",
    "SYSTEM_RESERVE",
    "TOTAL_FIELDS_LIMIT",
    "BudgetCheck",
    "budget_for",
    "check_budget",
]

#: Mirrors ``ContentIndex`` in ``infra/constants/_services/content_index.py``; a test holds
#: the two equal (CDK cannot import the Lambda code, and the reverse is not allowed).
TOTAL_FIELDS_LIMIT = 12000
BASELINE_RESERVE: Mapping[Family, int] = {Family.ASSETS: 300, Family.ENTITIES: 300}
SYSTEM_RESERVE: Mapping[Family, int] = {Family.ASSETS: 400, Family.ENTITIES: 200}


def budget_for(family: Family, *, system: bool) -> int:
    """Fields one partition's blocks may add to ``family``: the system reserve for the
    seeded catalog, and what is left after both reserves for a tenant."""
    if system:
        return SYSTEM_RESERVE[family]
    return TOTAL_FIELDS_LIMIT - BASELINE_RESERVE[family] - SYSTEM_RESERVE[family]


@dataclass(frozen=True)
class BudgetCheck:
    """The outcome of one check: the family, what it would hold, and the budget."""

    family: Family | None
    used: int
    budget: int

    @property
    def exceeded(self) -> bool:
        return self.family is not None and self.used > self.budget


def check_budget(
    *,
    namespace: str,
    kind: str | None,
    mapping: Mapping[str, Any],
    existing: Iterable[tuple[str, str, Mapping[str, Any]]],
    system: bool,
) -> BudgetCheck:
    """Whether publishing ``mapping`` for ``namespace`` keeps the partition within budget.

    Args:
        namespace: The publishing block's namespace.
        kind: Its document kind (``asset``, ``segment``, ``entity``) or ``None`` when its
            fields are written on no content document.
        mapping: The namespace's merged ``metadata.{ns}`` mapping including this major.
        existing: ``(namespace, kind, merged mapping)`` of the partition's other
            published blocks. An entry for ``namespace`` itself is ignored: ``mapping``
            already carries its earlier majors.
        system: Whether the partition is the seeded system catalog.
    """
    family = FAMILY_BY_KIND.get(kind or "")
    if family is None:
        return BudgetCheck(None, 0, 0)
    used = derivation_from_mapping(namespace, kind or "", mapping).field_count
    for other, other_kind, other_mapping in existing:
        if other == namespace or FAMILY_BY_KIND.get(other_kind) is not family:
            continue
        used += derivation_from_mapping(other, other_kind, other_mapping).field_count
    return BudgetCheck(family, used, budget_for(family, system=system))

"""Shared metadata value objects for the entity metadata plane (parity with Assets).

The Entity domain has no ``models.py`` ``ComplianceStatus`` like Assets does, so
the compiled-schema validator and the write path share this one
small enum. Same three tokens as ``assets.domain.models.ComplianceStatus`` — the
contracts' ``complianceStatus`` vocabulary (``contracts/events/common.defs``).
"""

from __future__ import annotations

from enum import StrEnum


class ComplianceStatus(StrEnum):
    """Whether an entity's metadata satisfies its applied schemas."""

    COMPLIANT = "compliant"
    NON_COMPLIANT = "non_compliant"
    UNVALIDATED = "unvalidated"

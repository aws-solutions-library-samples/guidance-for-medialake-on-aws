"""Reserved tenant ids are refused at validation, in any casing.

``SYSTEM`` and ``PLATFORM`` are addressed as ``TENANT#{id}`` on the same tables as
real tenants — ``SYSTEM`` owns the shipped template library and ``PLATFORM`` owns
deployment-authored platform-scope content. A tenant provisioned under either id
would read and write shared content as if it owned it, so the id is refused
case-insensitively rather than by exact match: ``system`` differs from ``SYSTEM``
only in case, and the partition comparison is case-insensitive.

Pure-Python domain tests, no AWS.
"""

from __future__ import annotations

import pytest
from domain.validation import (
    RESERVED_TENANT_IDS,
    is_reserved_tenant_id,
    validate_tenant_id,
)


class TestIsReservedTenantId:
    def test_the_reserved_set(self) -> None:
        assert {"system", "platform"} == RESERVED_TENANT_IDS

    @pytest.mark.parametrize(
        "value",
        ["system", "SYSTEM", "System", "sYsTeM", "platform", "PLATFORM", "Platform", " system "],
    )
    def test_reserved_in_any_casing(self, value: str) -> None:
        assert is_reserved_tenant_id(value) is True

    @pytest.mark.parametrize("value", ["tnt-abc", "t-1", "systems", "sub-platform", "", None])
    def test_ordinary_ids_are_not_reserved(self, value: str | None) -> None:
        assert is_reserved_tenant_id(value) is False


class TestValidateTenantId:
    @pytest.mark.parametrize("value", ["system", "platform"])
    def test_reserved_id_is_rejected(self, value: str) -> None:
        errors = validate_tenant_id(value)
        assert any("reserved" in e for e in errors)

    @pytest.mark.parametrize("value", ["SYSTEM", "Platform", "sYsTeM"])
    def test_reserved_id_in_other_casing_is_rejected(self, value: str) -> None:
        """Upper case also trips the lowercase-only format rule; both must fire."""
        errors = validate_tenant_id(value)
        assert any("reserved" in e for e in errors)

    def test_an_ordinary_id_passes(self) -> None:
        assert validate_tenant_id("tnt-abc123") == []

    def test_a_near_miss_passes(self) -> None:
        assert validate_tenant_id("systems") == []
        assert validate_tenant_id("platform-a") == []

"""Unit tests for the tenant partition model.

The partition is the single encoding of ownership authority: reserved ids are
matched case-insensitively, ``scope`` is derived from the partition, and the
owner is recoverable from a bare ``TENANT#{id}`` partition key.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.partitions import (
    PLATFORM_TENANT_ID,
    RESERVED_TENANT_IDS,
    SYSTEM_TENANT_ID,
    is_reserved_tenant_id,
    is_service_write_only_partition,
    scope_for_partition,
    tenant_from_pk,
)


class TestReservedIds:
    def test_the_two_reserved_ids(self) -> None:
        assert {"SYSTEM", "PLATFORM"} == RESERVED_TENANT_IDS
        assert SYSTEM_TENANT_ID == "SYSTEM"
        assert PLATFORM_TENANT_ID == "PLATFORM"

    @pytest.mark.parametrize(
        "value", ["SYSTEM", "system", "System", "sYsTeM", "PLATFORM", "platform", "  system  "]
    )
    def test_reserved_in_any_casing(self, value: str) -> None:
        assert is_reserved_tenant_id(value) is True

    @pytest.mark.parametrize("value", ["t-1", "tnt_abc", "systems", "platformer", "", None])
    def test_ordinary_ids_are_not_reserved(self, value: str | None) -> None:
        assert is_reserved_tenant_id(value) is False

    def test_only_system_is_service_write_only(self) -> None:
        assert is_service_write_only_partition("SYSTEM") is True
        assert is_service_write_only_partition("system") is True
        assert is_service_write_only_partition("PLATFORM") is False
        assert is_service_write_only_partition("t-1") is False


class TestScopeDerivation:
    def test_reserved_partitions_are_platform_scope(self) -> None:
        assert scope_for_partition(SYSTEM_TENANT_ID) == "platform"
        assert scope_for_partition(PLATFORM_TENANT_ID) == "platform"

    def test_a_real_tenant_is_tenant_scope(self) -> None:
        assert scope_for_partition("t-1") == "tenant"
        assert scope_for_partition("") == "tenant"
        assert scope_for_partition(None) == "tenant"


class TestTenantFromPk:
    def test_extracts_from_a_bare_partition_key(self) -> None:
        assert tenant_from_pk("TENANT#t-1") == "t-1"
        assert tenant_from_pk("TENANT#SYSTEM") == "SYSTEM"

    def test_tolerates_a_composite_key(self) -> None:
        assert tenant_from_pk("TENANT#t-1#TEAM#x") == "t-1"

    @pytest.mark.parametrize("value", ["", None, "PACKAGE#p", "tenant#t-1"])
    def test_returns_empty_for_a_non_tenant_key(self, value: str | None) -> None:
        assert tenant_from_pk(value) == ""


class TestSingleDefinition:
    """The reserved ids are defined once, in shared_utilities, and re-exported here.

    The runtime registry writes deployment-wide model rows under ``PLATFORM`` and may
    not import this domain, so the shared module is
    the definition and this one is an alias. Identity, not equality: a second literal
    that happened to match today would be free to drift tomorrow.
    """

    def test_names_are_the_shared_objects(self) -> None:
        from shared_utilities import reserved_tenants
        from templates.domain import partitions

        assert partitions.PLATFORM_TENANT_ID is reserved_tenants.PLATFORM_TENANT_ID
        assert partitions.SYSTEM_TENANT_ID is reserved_tenants.SYSTEM_TENANT_ID
        assert partitions.RESERVED_TENANT_IDS is reserved_tenants.RESERVED_TENANT_IDS
        assert partitions.is_reserved_tenant_id is reserved_tenants.is_reserved_tenant_id

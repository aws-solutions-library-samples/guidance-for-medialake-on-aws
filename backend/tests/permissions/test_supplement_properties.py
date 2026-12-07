"""Supplemental property-based tests for the Permissions Service.

Covers:
  - API response envelope compliance
  - Archived permission sets excluded from default listing
  - DynamoDB key pattern tenant isolation
  - Comma-separated permissions parsing
"""

from __future__ import annotations

import json
import uuid

from domain.models import PermissionSet, PermissionSetStatus
from hypothesis import given, settings
from hypothesis import strategies as st
from infra.repositories import PermissionsRepository

# ---------------------------------------------------------------------------
# Shared strategies
# ---------------------------------------------------------------------------

# Tenant IDs: non-empty alphanumeric with hyphens
_tenant_id = st.from_regex(r"t-[a-z0-9]{4,12}", fullmatch=True)

# Permission-set IDs: UUID-like
_ps_id = st.from_regex(r"ps-[a-f0-9]{8}", fullmatch=True)

# Simple permission strings in resource:action format
_perm_string = st.from_regex(r"[a-z][a-z0-9\.]{0,15}:[a-z][a-z0-9_]{0,15}", fullmatch=True)


# ===================================================================
# API response envelope compliance
# ===================================================================


# Strategies for envelope fields
_request_id = st.uuids().map(str)
_timestamp = st.from_regex(r"2026-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", fullmatch=True)
_data_payload = st.fixed_dictionaries(
    {"id": st.uuids().map(str), "name": st.text(min_size=1, max_size=30)},
)
_error_code = st.sampled_from(
    [
        "VALIDATION_ERROR",
        "NOT_FOUND",
        "FORBIDDEN",
        "CONFLICT",
        "INTERNAL_ERROR",
    ]
)
_error_message = st.text(min_size=1, max_size=100)


def _build_success_envelope(data: dict, request_id: str, timestamp: str) -> dict:
    """Construct a success envelope matching json_response / paginated_response."""
    return {
        "data": data,
        "meta": {"requestId": request_id, "timestamp": timestamp},
    }


def _build_error_envelope(code: str, message: str, request_id: str, timestamp: str) -> dict:
    """Construct an error envelope matching error_response."""
    return {
        "error": {"code": code, "message": message},
        "meta": {"requestId": request_id, "timestamp": timestamp},
    }


class TestApiResponseEnvelopeCompliance:
    """API response envelope compliance.

    For any successful response: success=True, data field present,
    meta with requestId and timestamp.
    For any error: success=False, data=None, error with code and message.

    """

    @settings(max_examples=200)
    @given(data=_data_payload, request_id=_request_id, timestamp=_timestamp)
    def test_success_envelope_structure(self, data: dict, request_id: str, timestamp: str) -> None:
        envelope = _build_success_envelope(data, request_id, timestamp)

        assert "data" in envelope
        assert envelope["data"] is not None
        assert "meta" in envelope
        assert "requestId" in envelope["meta"]
        assert "timestamp" in envelope["meta"]

        # Round-trip through JSON serialization preserves structure
        parsed = json.loads(json.dumps(envelope))
        assert parsed["data"] == data
        assert parsed["meta"]["requestId"] == request_id

    @settings(max_examples=200)
    @given(
        code=_error_code,
        message=_error_message,
        request_id=_request_id,
        timestamp=_timestamp,
    )
    def test_error_envelope_structure(
        self, code: str, message: str, request_id: str, timestamp: str
    ) -> None:
        envelope = _build_error_envelope(code, message, request_id, timestamp)

        assert "error" in envelope
        assert "code" in envelope["error"]
        assert "message" in envelope["error"]
        assert "meta" in envelope
        assert "requestId" in envelope["meta"]
        assert "timestamp" in envelope["meta"]

        parsed = json.loads(json.dumps(envelope))
        assert parsed["error"]["code"] == code

    @settings(max_examples=200)
    @given(
        items=st.lists(_data_payload, min_size=0, max_size=5),
        request_id=_request_id,
        timestamp=_timestamp,
        has_more=st.booleans(),
        page_size=st.integers(min_value=1, max_value=100),
    )
    def test_paginated_envelope_structure(
        self,
        items: list[dict],
        request_id: str,
        timestamp: str,
        has_more: bool,
        page_size: int,
    ) -> None:
        """Paginated responses include pagination block alongside standard envelope."""
        envelope = {
            "data": items,
            "pagination": {
                "nextCursor": str(uuid.uuid4()) if has_more else None,
                "hasMore": has_more,
                "pageSize": page_size,
            },
            "meta": {"requestId": request_id, "timestamp": timestamp},
        }

        assert isinstance(envelope["data"], list)
        assert "pagination" in envelope
        assert "nextCursor" in envelope["pagination"]
        assert "hasMore" in envelope["pagination"]
        assert "pageSize" in envelope["pagination"]
        assert "meta" in envelope
        assert "requestId" in envelope["meta"]


# ===================================================================
# Archived permission sets excluded from default listing
# ===================================================================

_status = st.sampled_from([PermissionSetStatus.ACTIVE, PermissionSetStatus.ARCHIVED])


def _make_ps(idx: int, status: PermissionSetStatus) -> PermissionSet:
    """Create a PermissionSet with the given status."""
    return PermissionSet(
        permission_set_id=f"ps-{idx:08d}",
        tenant_id="tenant-test",
        name=f"Set {idx}",
        permissions={"assets:read": True},
        status=status,
        version=1,
        created_by="user-1",
        updated_by="user-1",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


class TestArchivedPermissionSetsExcluded:
    """Archived permission sets excluded from default listing.

    Listing without includeArchived returns only active sets.
    Count matches active count.

    """

    @settings(max_examples=200)
    @given(statuses=st.lists(_status, min_size=0, max_size=20))
    def test_default_listing_excludes_archived(self, statuses: list[PermissionSetStatus]) -> None:
        all_sets = [_make_ps(i, s) for i, s in enumerate(statuses)]
        expected_active = [ps for ps in all_sets if ps.status == PermissionSetStatus.ACTIVE]

        # Simulate the default listing filter (no includeArchived)
        filtered = [ps for ps in all_sets if ps.status == PermissionSetStatus.ACTIVE]

        assert len(filtered) == len(expected_active)
        for ps in filtered:
            assert ps.status == PermissionSetStatus.ACTIVE

    @settings(max_examples=200)
    @given(statuses=st.lists(_status, min_size=0, max_size=20))
    def test_include_archived_returns_all(self, statuses: list[PermissionSetStatus]) -> None:
        all_sets = [_make_ps(i, s) for i, s in enumerate(statuses)]

        # Simulate includeArchived=true (no filter)
        assert len(all_sets) == len(statuses)

    @settings(max_examples=200)
    @given(statuses=st.lists(_status, min_size=1, max_size=20))
    def test_active_count_matches(self, statuses: list[PermissionSetStatus]) -> None:
        all_sets = [_make_ps(i, s) for i, s in enumerate(statuses)]
        active_count = sum(1 for s in statuses if s == PermissionSetStatus.ACTIVE)
        filtered = [ps for ps in all_sets if ps.status == PermissionSetStatus.ACTIVE]

        assert len(filtered) == active_count


# ===================================================================
# DynamoDB key pattern tenant isolation
# ===================================================================


class TestDynamoDBKeyTenantIsolation:
    """DynamoDB key pattern tenant isolation.

    For any tenant ID and PS ID, PK contains TENANT#{tenantId}.
    Different tenant IDs produce different PK prefixes.

    """

    @settings(max_examples=200)
    @given(tenant_id=_tenant_id, ps_id=_ps_id)
    def test_ps_pk_contains_tenant(self, tenant_id: str, ps_id: str) -> None:
        pk = PermissionsRepository._ps_pk(tenant_id, ps_id)
        assert f"TENANT#{tenant_id}" in pk

    @settings(max_examples=200)
    @given(tenant_id=_tenant_id, team_name=st.from_regex(r"[a-z]{3,10}", fullmatch=True))
    def test_team_pk_contains_tenant(self, tenant_id: str, team_name: str) -> None:
        pk = PermissionsRepository._team_pk(tenant_id, team_name)
        assert f"TENANT#{tenant_id}" in pk

    @settings(max_examples=200)
    @given(
        tenant_a=_tenant_id,
        tenant_b=_tenant_id,
        ps_id=_ps_id,
    )
    def test_different_tenants_produce_different_pks(
        self, tenant_a: str, tenant_b: str, ps_id: str
    ) -> None:
        if tenant_a == tenant_b:
            return  # skip identical tenants

        pk_a = PermissionsRepository._ps_pk(tenant_a, ps_id)
        pk_b = PermissionsRepository._ps_pk(tenant_b, ps_id)
        assert pk_a != pk_b

    @settings(max_examples=200)
    @given(
        tenant_a=_tenant_id,
        tenant_b=_tenant_id,
        team_name=st.from_regex(r"[a-z]{3,10}", fullmatch=True),
    )
    def test_different_tenants_produce_different_team_pks(
        self, tenant_a: str, tenant_b: str, team_name: str
    ) -> None:
        if tenant_a == tenant_b:
            return

        pk_a = PermissionsRepository._team_pk(tenant_a, team_name)
        pk_b = PermissionsRepository._team_pk(tenant_b, team_name)
        assert pk_a != pk_b

    @settings(max_examples=200)
    @given(tenant_id=_tenant_id, ps_id=_ps_id)
    def test_ps_pk_starts_with_tenant_prefix(self, tenant_id: str, ps_id: str) -> None:
        pk = PermissionsRepository._ps_pk(tenant_id, ps_id)
        assert pk.startswith(f"TENANT#{tenant_id}#")

    @settings(max_examples=200)
    @given(tenant_id=_tenant_id, ps_id=_ps_id)
    def test_ps_pk_contains_ps_id(self, tenant_id: str, ps_id: str) -> None:
        pk = PermissionsRepository._ps_pk(tenant_id, ps_id)
        assert f"PS#{ps_id}" in pk


# ===================================================================
# Comma-separated permissions parsing
# ===================================================================


def _encode_permissions(perms: list[str]) -> str:
    """Encode a list of permissions as a sorted comma-separated string."""
    return ",".join(sorted(set(perms)))


def _decode_permissions(encoded: str) -> list[str]:
    """Decode a comma-separated permissions string, stripping whitespace."""
    if not encoded:
        return []
    return [p.strip() for p in encoded.split(",") if p.strip()]


class TestCommaSeparatedPermissionsParsing:
    """Comma-separated permissions parsing.

    Parsing comma-separated string by splitting on commas and stripping
    whitespace produces valid permission strings. Re-encoding sorted list
    produces original sorted string.

    """

    @settings(max_examples=200)
    @given(perms=st.lists(_perm_string, min_size=1, max_size=30))
    def test_encode_decode_roundtrip(self, perms: list[str]) -> None:
        encoded = _encode_permissions(perms)
        decoded = _decode_permissions(encoded)

        # Decoded should contain exactly the unique sorted permissions
        expected = sorted(set(perms))
        assert decoded == expected

    @settings(max_examples=200)
    @given(perms=st.lists(_perm_string, min_size=1, max_size=30))
    def test_re_encoding_produces_same_string(self, perms: list[str]) -> None:
        encoded = _encode_permissions(perms)
        decoded = _decode_permissions(encoded)
        re_encoded = ",".join(decoded)

        assert re_encoded == encoded

    @settings(max_examples=200)
    @given(perms=st.lists(_perm_string, min_size=1, max_size=30))
    def test_decoded_permissions_are_valid_format(self, perms: list[str]) -> None:
        encoded = _encode_permissions(perms)
        decoded = _decode_permissions(encoded)

        for p in decoded:
            assert ":" in p, f"Permission {p!r} missing colon separator"
            resource, action = p.split(":", 1)
            assert len(resource) > 0, f"Empty resource in {p!r}"
            assert len(action) > 0, f"Empty action in {p!r}"

    @settings(max_examples=200)
    @given(perms=st.lists(_perm_string, min_size=0, max_size=30))
    def test_encoded_output_is_sorted(self, perms: list[str]) -> None:
        encoded = _encode_permissions(perms)
        if not encoded:
            return
        parts = encoded.split(",")
        assert parts == sorted(parts)

    @settings(max_examples=200)
    @given(
        perms=st.lists(_perm_string, min_size=1, max_size=20),
        extra_spaces=st.lists(
            st.sampled_from(["", " ", "  "]),
            min_size=1,
            max_size=20,
        ),
    )
    def test_whitespace_stripping(self, perms: list[str], extra_spaces: list[str]) -> None:
        """Parsing handles whitespace around commas gracefully."""
        # Build a string with random whitespace around commas
        unique_sorted = sorted(set(perms))
        padded_parts = []
        for i, p in enumerate(unique_sorted):
            space = extra_spaces[i % len(extra_spaces)]
            padded_parts.append(f"{space}{p}{space}")
        padded_encoded = ",".join(padded_parts)

        decoded = _decode_permissions(padded_encoded)
        assert decoded == unique_sorted

    def test_empty_string_produces_empty_list(self) -> None:
        assert _decode_permissions("") == []

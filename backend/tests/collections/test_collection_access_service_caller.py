"""A pipeline acting as itself (a service caller with no actor) and the collections shared with
everyone. The policy lives in ``SERVICE_PUBLIC_LEVEL`` and ``SERVICE_PUBLIC_CAN_DELETE``; these
tests read the constants where they can, so a change of policy changes one place and its tests.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from shared_utilities import collection_access as access

NOW = datetime(2026, 12, 14, tzinfo=UTC)
SERVICE = {"user_id": "", "tenant_id": "t1", "is_service": True, "team_roles": {}}


def _row(cid="c1", *, tenant_level=None, parent=None, inherit=False, status="active", owner="u1"):
    return {
        "id": cid,
        "status": status,
        "owner": {"kind": "user", "id": owner},
        "parent_id": parent,
        "inherit": inherit,
        "grants": {
            "users": {},
            "teams": {},
            "tenant": {"level": tenant_level} if tenant_level else {},
        },
        "tenant_id": "t1",
    }


def _decide(rows, caller=SERVICE, *, wide=True):
    return access.effective_access(caller, rows, NOW, tenant_wide_allowed=wide)


@pytest.mark.parametrize("level", ["viewer", "contributor", "editor"])
def test_a_collection_shared_with_everyone_is_usable_at_the_service_policy(level):
    decision = _decide([_row(tenant_level=level)])
    assert decision.level == access.SERVICE_PUBLIC_LEVEL
    assert access.can_edit(decision)
    assert access.can_delete(decision) is access.SERVICE_PUBLIC_CAN_DELETE


def test_a_private_collection_is_not_found_for_the_service():
    decision = _decide([_row()])
    assert decision.level == access.Level.NONE and not access.can_read(decision)


def test_the_tenant_setting_off_makes_even_a_shared_collection_private():
    assert _decide([_row(tenant_level="editor")], wide=False).level == access.Level.NONE


def test_a_share_inherited_from_a_parent_counts():
    rows = [_row("child", parent="top", inherit=True), _row("top", tenant_level="viewer")]
    assert _decide(rows).level == access.SERVICE_PUBLIC_LEVEL


def test_a_parent_share_does_not_reach_a_child_that_does_not_inherit():
    rows = [_row("child", parent="top", inherit=False), _row("top", tenant_level="viewer")]
    assert _decide(rows).level == access.Level.NONE


def test_another_tenants_row_is_never_visible():
    row = _row(tenant_level="editor")
    row["tenant_id"] = "t2"
    assert _decide([row]).level == access.Level.NONE


def test_an_expired_share_gives_nothing():
    row = _row()
    row["grants"]["tenant"] = {"level": "editor", "expiresAt": "2026-01-01T00:00:00Z"}
    assert _decide([row]).level == access.Level.NONE


def test_a_service_with_no_flag_and_no_user_is_still_not_found():
    caller = {**SERVICE, "is_service": False}
    assert _decide([_row(tenant_level="editor")], caller).level == access.Level.NONE


def test_a_user_caller_without_the_flag_gets_only_the_share_level():
    caller = {"user_id": "u9", "tenant_id": "t1", "team_roles": {}}
    assert _decide([_row(tenant_level="viewer")], caller).level == access.Level.VIEWER


def test_the_service_may_carry_its_own_id_and_still_matches_no_user_owner():
    caller = {**SERVICE, "user_id": "service:pipeline-node"}
    assert _decide([_row()], caller).level == access.Level.NONE
    assert _decide([_row(tenant_level="viewer")], caller).level == access.SERVICE_PUBLIC_LEVEL


def test_a_deleted_collection_is_seen_only_when_the_policy_lets_the_service_delete():
    decision = _decide([_row(tenant_level="editor", status="deleted")])
    assert (
        decision.deleted is access.SERVICE_PUBLIC_CAN_DELETE or decision.level == access.Level.NONE
    )


def test_the_service_never_owns_what_a_user_owns():
    # no user id of "" or the placeholder matches an owner
    assert _decide([_row(owner="")]).level == access.Level.NONE

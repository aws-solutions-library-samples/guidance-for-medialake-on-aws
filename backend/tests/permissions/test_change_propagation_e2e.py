"""Change-propagation bounded-window contract, end-to-end.

Every test here drives the **real** chain and derives the worker's input from
the **real** upstream (retro A-3 — do NOT fabricate the EventBridge
detail dict):

    real PermissionsService.<mutation>  →  real shared_utilities.publish_event
      →  captured EventBridge Entry  →  real resolution-worker ``handler``
      →  real ``RESOLVED_PERMISSIONS`` item  →  real ``pre_token_gen.handler``
      →  the ``custom:permissions`` claim

Proving the **effect** (a capability appears / disappears in the minted token),
not merely that an event fired ("deployed ≠ enforcing", retro).

Covers:
  * AC #1/#3 — grant then revoke round-trip (capability present, then absent).
  * AC #2   — a ``PermissionSetUpdated`` event fans out to a direct **USER**
              assignee, not only teams (+ a control-reachability test-of-the-test
              proving the USER pass is load-bearing).
  * AC #1   — restore re-resolves (restore now emits ``PermissionSetUpdated``).
  * AC #7e  — the worker ``handler(event, ctx)`` entry point for each branch
              (principal-assignment, PS-lifecycle fan-out, and an unhandled
              routed payload that must NOT silently no-op).
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TENANT = "tenant-prop"
USER_SUB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
TEAM_NAME = "Editors"
PERMISSIONS_TABLE_NAME = "test-permissions-prop"
USERS_TABLE_NAME = "test-users-prop"
TEAMS_TABLE_NAME = "test-teams-prop"

# parents[2] is the backend/ package root (backend/tests/permissions/<file>).
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
_WORKER_HANDLER = _BACKEND_ROOT / "src/permissions/workers/resolve_team_permissions/handler.py"


# ---------------------------------------------------------------------------
# Real-upstream plumbing (A-3): capture what the service really publishes and
# reshape it into the EventBridge event the worker really receives.
# ---------------------------------------------------------------------------


@contextmanager
def _capture_published_events():
    """Capture EventBridge Entries the real ``publish_event`` emits.

    Sets ``EVENT_BUS_NAME`` (so ``publish_event`` does not short-circuit) and
    replaces the events client with a fake whose ``put_events`` records each
    Entry. The serialization (``asdict`` → Detail JSON, Source/DetailType from
    the dataclass literals) is the REAL production code path — we only intercept
    the network call, so the captured payload is byte-for-byte what production
    would put on the bus.
    """
    import shared_utilities.events as events_mod

    entries: list[dict[str, Any]] = []

    class _FakeEventsClient:
        def put_events(self, Entries):  # noqa: N803 (boto3 kwarg name)
            entries.extend(Entries)
            return {"FailedEntryCount": 0, "Entries": [{"EventId": "x"} for _ in Entries]}

    prev_bus = os.environ.get("EVENT_BUS_NAME")
    os.environ["EVENT_BUS_NAME"] = "test-bus"
    with patch.object(events_mod, "_get_client", return_value=_FakeEventsClient()):
        try:
            yield entries
        finally:
            if prev_bus is None:
                os.environ.pop("EVENT_BUS_NAME", None)
            else:
                os.environ["EVENT_BUS_NAME"] = prev_bus


def _entry_to_eventbridge_event(entry: dict[str, Any]) -> dict[str, Any]:
    """Reshape a captured put_events Entry into the EventBridge event dict.

    EventBridge delivers ``source`` / ``detail-type`` / ``detail`` (kebab-case
    ``detail-type``) to the Lambda — matching what the worker reads.
    """
    return {
        "source": entry["Source"],
        "detail-type": entry["DetailType"],
        "detail": json.loads(entry["Detail"]),
    }


def _events_of_type(entries: list[dict[str, Any]], detail_type: str) -> list[dict[str, Any]]:
    return [_entry_to_eventbridge_event(e) for e in entries if e["DetailType"] == detail_type]


def _load_worker():
    """Load the resolution worker by file path (avoids handler.py name clashes)."""
    spec = importlib.util.spec_from_file_location("_prop_worker_handler", _WORKER_HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.PERMISSIONS_TABLE_NAME = PERMISSIONS_TABLE_NAME
    return module


@pytest.fixture(autouse=True)
def _no_teams_table_leak():
    yield
    os.environ.pop("TEAMS_TABLE_NAME", None)


def _create_table(name: str):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _build_pre_token_event(user_sub: str, groups: list[str] | None = None) -> dict:
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "region": "us-east-1",
        "userPoolId": "us-east-1_test",
        "userName": user_sub,
        "request": {
            "userAttributes": {"sub": user_sub, "email": "prop@example.com"},
            "groupConfiguration": {"groupsToOverride": groups or []},
            "scopes": ["openid"],
        },
        "response": {},
    }


def _get_pre_token_handler():
    import auth.pre_token_gen.handler as mod

    mod._users_table = None
    mod._permissions_table = None
    mod._dynamodb_resource = None
    return mod


def _service(repo):
    from permissions.domain.services import PermissionsService

    return PermissionsService(repo)


def _token_scopes(user_sub: str, groups: list[str] | None = None) -> set[str]:
    """``groups`` is shorthand for "the user is in these teams in TENANT": it
    writes Teams' per-member row, which is what pre-token reads."""
    if groups:
        boto3.resource("dynamodb", region_name="us-east-1").Table(TEAMS_TABLE_NAME).put_item(
            Item={
                "PK": f"TENANT#{TENANT}#USER#{user_sub}",
                "SK": "TEAMS",
                "team_ids": set(groups),
            }
        )
    mod = _get_pre_token_handler()
    result = mod.handler(_build_pre_token_event(user_sub, groups=groups), MagicMock())
    access_claims = result["response"]["claimsAndScopeOverrideDetails"]["accessTokenGeneration"][
        "claimsToAddOrOverride"
    ]
    if "custom:permissions" not in access_claims:
        return set()
    raw = access_claims["custom:permissions"]
    return set(raw.split(",")) if raw else set()


def _setup_tables():
    os.environ["PERMISSIONS_TABLE_NAME"] = PERMISSIONS_TABLE_NAME
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
    os.environ["TEAMS_TABLE_NAME"] = TEAMS_TABLE_NAME
    _create_table(PERMISSIONS_TABLE_NAME)
    _create_table(TEAMS_TABLE_NAME)
    users_table = _create_table(USERS_TABLE_NAME)
    users_table.put_item(
        Item={"PK": f"USER#{USER_SUB}", "SK": "ACTIVE_TENANT", "tenant_id": TENANT}
    )
    # A pointer is honoured only with a matching membership row.
    users_table.put_item(
        Item={"PK": f"USER#{USER_SUB}", "SK": f"MEMBERSHIP#TENANT#{TENANT}", "tenant_id": TENANT}
    )


# ---------------------------------------------------------------------------
# AC #1 / #3 — grant then revoke round-trip through the real chain.
# ---------------------------------------------------------------------------


@mock_aws
def test_grant_then_revoke_round_trip_reaches_and_leaves_the_token():
    from permissions.domain.models import PermissionSet, PrincipalType
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-grant",
            tenant_id=TENANT,
            name="Grantable",
            description="",
            permissions={"assets:read": True},
        )
    )

    # --- GRANT: real assign_principal(USER) → real published event → worker ---
    with _capture_published_events() as entries:
        svc.assign_principal(
            tenant_id=TENANT,
            ps_id="ps-grant",
            principal_type=PrincipalType.USER,
            principal_id=USER_SUB,
            user_id="admin",
        )
    grant_events = _events_of_type(entries, "PrincipalPermissionSetAssigned")
    assert len(grant_events) == 1, "assign_principal(USER) must publish exactly one event"

    worker.handler(grant_events[0], MagicMock())

    # Effect: capability is present in the minted token (no team groups).
    assert "assets:read" in _token_scopes(USER_SUB, groups=[])

    # --- REVOKE: real unassign_principal(USER) → real published event → worker ---
    with _capture_published_events() as entries:
        svc.unassign_principal(
            tenant_id=TENANT,
            ps_id="ps-grant",
            principal_type=PrincipalType.USER,
            principal_id=USER_SUB,
        )
    revoke_events = _events_of_type(entries, "PrincipalPermissionSetUnassigned")
    assert len(revoke_events) == 1

    worker.handler(revoke_events[0], MagicMock())

    # Effect: the revoked capability is ABSENT on the next token mint.
    assert "assets:read" not in _token_scopes(USER_SUB, groups=[])


@mock_aws
def test_archive_revocation_leaves_the_token():
    """AC #3 — the OTHER revocation trigger (archive), proven to the token claim.

    AC #3 names two revocation triggers: ``unassign_principal`` (covered by the
    round-trip above) **and** ``archive_permission_set`` on a set the principal
    still holds. The restore test proves archive drops the capability from the
    resolved *item*, but AC #3 requires the capability be **absent from
    ``custom:permissions`` on the next token mint** — the effect, not the
    intermediate item. Drive archive all the way through the real pre_token_gen
    endpoint.
    """
    from permissions.domain.models import PermissionSet, PrincipalType
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-arch",
            tenant_id=TENANT,
            name="Archivable",
            description="",
            permissions={"assets:read": True},
        )
    )
    # Grant through the real chain and confirm the capability reaches the token.
    with _capture_published_events() as entries:
        svc.assign_principal(
            tenant_id=TENANT,
            ps_id="ps-arch",
            principal_type=PrincipalType.USER,
            principal_id=USER_SUB,
            user_id="admin",
        )
    worker.handler(_events_of_type(entries, "PrincipalPermissionSetAssigned")[0], MagicMock())
    assert "assets:read" in _token_scopes(USER_SUB, groups=[])

    # Archive the still-held set → real PermissionSetDeleted event → worker.
    with _capture_published_events() as entries:
        svc.archive_permission_set(tenant_id=TENANT, ps_id="ps-arch", user_id="admin")
    worker.handler(_events_of_type(entries, "PermissionSetDeleted")[0], MagicMock())

    # Effect: the archived set's capability is ABSENT from the minted token.
    assert "assets:read" not in _token_scopes(USER_SUB, groups=[]), (
        "archiving a held set must remove its capability from custom:permissions on "
        "the next token mint (AC #3 revocation via archive, not just unassign)"
    )


# ---------------------------------------------------------------------------
# AC #3 — TEAM-principal revocation reaches the token via the group→team union.
# ---------------------------------------------------------------------------


@mock_aws
def test_team_unassign_revocation_leaves_the_token():
    """AC #3 — ``unassign_principal`` on a **TEAM** disappears from the token.

    AC #3 covers unassign "on a user/**team**". The USER half round-trips to the
    token above; this proves the TEAM half end-to-end: a capability a user gets
    **through their team's** permission set (the Cognito group→team union in
    ``pre_token_gen``) disappears from ``custom:permissions`` after the team is
    unassigned and the real event drives the worker.
    """
    from permissions.domain.models import PermissionSet, PrincipalType
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-team",
            tenant_id=TENANT,
            name="TeamGrant",
            description="",
            permissions={"collections:list": True},
        )
    )
    # Grant to the TEAM through the real service → real events → worker.
    with _capture_published_events() as entries:
        svc.assign_principal(
            tenant_id=TENANT,
            ps_id="ps-team",
            principal_type=PrincipalType.TEAM,
            principal_id=TEAM_NAME,
            user_id="admin",
        )
    # TEAM assignment publishes the subject-agnostic event AND the team-specific
    # one; either drives the worker's team recompute — use the principal event.
    worker.handler(_events_of_type(entries, "PrincipalPermissionSetAssigned")[0], MagicMock())

    # A user in that Cognito group sees the team capability in their token.
    assert "collections:list" in _token_scopes(USER_SUB, groups=[TEAM_NAME])

    # Unassign the TEAM → real PrincipalPermissionSetUnassigned event → worker.
    with _capture_published_events() as entries:
        svc.unassign_principal(
            tenant_id=TENANT,
            ps_id="ps-team",
            principal_type=PrincipalType.TEAM,
            principal_id=TEAM_NAME,
        )
    worker.handler(_events_of_type(entries, "PrincipalPermissionSetUnassigned")[0], MagicMock())

    # Effect: the team-derived capability is ABSENT even for a group member.
    assert "collections:list" not in _token_scopes(USER_SUB, groups=[TEAM_NAME]), (
        "unassigning a TEAM must remove the team-derived capability from a group "
        "member's custom:permissions on next refresh (AC #3 team revocation)"
    )


# ---------------------------------------------------------------------------
# AC #2 — a PS-lifecycle event fans out to a direct USER assignee, not only teams.
# ---------------------------------------------------------------------------


def _seed_user_and_team_on_set(repo, worker):
    """Assign ps-shared to both a USER and a TEAM and resolve both once."""
    from permissions.domain.models import PermissionSet

    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-shared",
            tenant_id=TENANT,
            name="Shared",
            description="",
            permissions={"assets:read": True},
        )
    )
    repo.assign_principal_permission_set(
        TENANT, "USER", USER_SUB, "ps-shared", assigned_by="a", assigned_at="2026-01-01T00:00:00Z"
    )
    repo.assign_principal_permission_set(
        TENANT, "TEAM", TEAM_NAME, "ps-shared", assigned_by="a", assigned_at="2026-01-01T00:00:00Z"
    )
    worker.resolve_principal(repo, TENANT, "USER", USER_SUB)
    worker.resolve_principal(repo, TENANT, "TEAM", TEAM_NAME)


@mock_aws
def test_ps_update_fans_out_to_user_and_team():
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    _seed_user_and_team_on_set(repo, worker)
    # Baseline: both principals hold only assets:read.
    assert set(repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB)) == {"assets:read"}
    assert set(repo.get_principal_resolved_permissions(TENANT, "TEAM", TEAM_NAME)) == {
        "assets:read"
    }

    # Real update: add a capability → real PermissionSetUpdated event → worker.
    with _capture_published_events() as entries:
        svc.update_permission_set(
            tenant_id=TENANT,
            ps_id="ps-shared",
            name=None,
            description=None,
            permissions={"assets:read": True, "collections:list": True},
            user_id="admin",
        )
    updated = _events_of_type(entries, "PermissionSetUpdated")
    assert len(updated) == 1

    worker.handler(updated[0], MagicMock())

    # BOTH the team AND the direct user are recomputed with the new capability.
    user_perms = set(repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB))
    team_perms = set(repo.get_principal_resolved_permissions(TENANT, "TEAM", TEAM_NAME))
    assert "collections:list" in team_perms, "team fan-out regressed"
    assert "collections:list" in user_perms, (
        "USER fan-out gap NOT closed — a direct user assignee stayed stale after a "
        "PermissionSetUpdated (this is exactly the original bug)"
    )


@mock_aws
def test_control_reachability_user_pass_is_load_bearing():
    """Test-of-the-test (A2-2): if the worker skips the USER pass, the user goes stale.

    Neuter ``query_principals_for_permission_set`` for USER (simulating the
    pre-3.4 teams-only worker) and prove the user is NOT recomputed — so the
    passing assertion above provably depends on the real USER fan-out, not on
    some incidental recompute.
    """
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    _seed_user_and_team_on_set(repo, worker)

    with _capture_published_events() as entries:
        svc.update_permission_set(
            tenant_id=TENANT,
            ps_id="ps-shared",
            name=None,
            description=None,
            permissions={"assets:read": True, "collections:list": True},
            user_id="admin",
        )
    updated = _events_of_type(entries, "PermissionSetUpdated")[0]

    # The worker's ``_repo()`` constructs ``infra.repositories.PermissionsRepository``
    # (resolved via the permissions root on sys.path) — a DIFFERENT class object
    # than the ``permissions.infra.repositories.PermissionsRepository`` this test
    # imported. Patch the class the worker actually instantiates, obtained from
    # the worker's own repo factory, so the neutered USER pass really takes effect.
    worker_repo_cls = type(worker._repo())
    real_query = worker_repo_cls.query_principals_for_permission_set

    def _teams_only(self, tenant_id, ps_id, principal_type):
        if principal_type == "USER":
            return []  # simulate the old, buggy teams-only fan-out
        return real_query(self, tenant_id, ps_id, principal_type)

    with patch.object(worker_repo_cls, "query_principals_for_permission_set", _teams_only):
        worker.handler(updated, MagicMock())

    # The team was recomputed; the user was NOT (stale) — proving the USER pass
    # carries the fix. If someone deletes the USER pass, the positive test above
    # goes red exactly like this.
    assert "collections:list" in set(
        repo.get_principal_resolved_permissions(TENANT, "TEAM", TEAM_NAME)
    )
    assert "collections:list" not in set(
        repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB)
    )


# ---------------------------------------------------------------------------
# AC #1 — restore re-resolves (restore now emits PermissionSetUpdated).
# ---------------------------------------------------------------------------


@mock_aws
def test_restore_publishes_update_and_reresolves():
    from permissions.domain.models import PermissionSet, PrincipalType
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-restore",
            tenant_id=TENANT,
            name="Restorable",
            description="",
            permissions={"assets:read": True},
        )
    )
    svc.assign_principal(
        tenant_id=TENANT,
        ps_id="ps-restore",
        principal_type=PrincipalType.USER,
        principal_id=USER_SUB,
        user_id="admin",
    )
    worker.resolve_principal(repo, TENANT, "USER", USER_SUB)
    assert "assets:read" in set(repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB))

    # Archive: capability drops out (archived sets are skipped in resolution).
    with _capture_published_events() as entries:
        svc.archive_permission_set(tenant_id=TENANT, ps_id="ps-restore", user_id="admin")
    archive_evt = _events_of_type(entries, "PermissionSetDeleted")[0]
    worker.handler(archive_evt, MagicMock())
    assert "assets:read" not in set(
        repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB)
    )

    # Restore: MUST now publish PermissionSetUpdated → worker re-resolves.
    with _capture_published_events() as entries:
        svc.restore_permission_set(tenant_id=TENANT, ps_id="ps-restore", user_id="admin")
    restore_events = _events_of_type(entries, "PermissionSetUpdated")
    assert len(restore_events) == 1, (
        "restore must publish PermissionSetUpdated (the original gap); it "
        "previously emitted nothing so a restored set never re-reached principals"
    )

    worker.handler(restore_events[0], MagicMock())
    assert "assets:read" in set(
        repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB)
    ), "restored capability did not return to the principal's resolved permissions"


# ---------------------------------------------------------------------------
# AC #7e — the worker handler entry point, each branch, with real event dicts.
# ---------------------------------------------------------------------------


@mock_aws
def test_handler_principal_assignment_branch_recomputes_single_principal():
    from permissions.domain.models import PermissionSet, PrincipalType
    from permissions.infra.repositories import PermissionsRepository

    _setup_tables()
    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    svc = _service(repo)
    worker = _load_worker()

    repo.create_permission_set(
        PermissionSet(
            permission_set_id="ps-x",
            tenant_id=TENANT,
            name="X",
            description="",
            permissions={"assets:read": True},
        )
    )
    with _capture_published_events() as entries:
        svc.assign_principal(
            tenant_id=TENANT,
            ps_id="ps-x",
            principal_type=PrincipalType.USER,
            principal_id=USER_SUB,
            user_id="admin",
        )
    evt = _events_of_type(entries, "PrincipalPermissionSetAssigned")[0]
    assert evt["detail"].get("principal_type") == "USER"
    assert evt["detail"].get("principal_id") == USER_SUB

    worker.handler(evt, MagicMock())
    assert repo.get_principal_resolved_permissions(TENANT, "USER", USER_SUB) is not None


@mock_aws
@pytest.mark.parametrize(
    ("source", "detail_type", "detail"),
    [
        # media-lake.teams payload (TeamMembershipEventsRule dead-route): carries
        # team_id / user_id, NOT the principal_type/id/permission_set_id the worker
        # branches on.
        (
            "media-lake.teams",
            "TeamMemberAdded",
            {"tenant_id": TENANT, "team_id": "team-123", "user_id": USER_SUB},
        ),
        # media-lake.users payload (UserLifecycleEventsRule dead-route): carries
        # user_id only. This is the SECOND dead-route rule (AC #6) — it must be
        # observable too, not just the teams rule.
        (
            "media-lake.users",
            "UserCreated",
            {"tenant_id": TENANT, "user_id": USER_SUB},
        ),
    ],
)
def test_handler_unhandled_routed_event_emits_metric_and_does_not_crash(
    source, detail_type, detail
):
    """A routed payload with no permission_set_id must NOT no-op silently.

    / AC #6: BOTH dead-route rules (``TeamMembershipEventsRule`` for
    ``media-lake.teams`` and ``UserLifecycleEventsRule`` for ``media-lake.users``)
    deliver payloads the worker cannot act on. Either one must emit an
    ``UnhandledRoutedEvent`` metric + warning rather than returning as if it did
    work — a silent no-op is the false coverage guarantee this story closes.
    """
    _setup_tables()
    worker = _load_worker()

    unhandled = {"source": source, "detail-type": detail_type, "detail": detail}

    with patch.object(worker.metrics, "add_metric") as add_metric:
        # Must not raise despite being unactionable.
        worker.handler(unhandled, MagicMock())

    metric_names = [kw.get("name") or (a[0] if a else None) for a, kw in add_metric.call_args_list]
    assert "UnhandledRoutedEvent" in metric_names, (
        f"an unactionable routed {source} event must emit the UnhandledRoutedEvent "
        "metric (observable), never a silent success"
    )


@mock_aws
def test_handler_missing_tenant_id_is_ignored():
    """No tenant_id → early return (tenant isolation guard), no crash."""
    _setup_tables()
    worker = _load_worker()
    worker.handler(
        {"source": "media-lake.permissions", "detail-type": "PermissionSetUpdated", "detail": {}},
        MagicMock(),
    )


@mock_aws
def test_editing_a_role_set_reaches_members_with_that_role():
    """A role is a principal: a change to its set reaches every member with the role.

    The member has no team and no direct grant. Their access is the viewer role,
    so the edit must travel set -> ROLE fan-out -> role row -> pre-token.
    """
    import boto3

    from permissions.infra.repositories import PermissionsRepository
    from shared_utilities.system_permission_sets import SYSTEM_VIEWER_ID, seed_tenant_system_sets

    _setup_tables()
    perms_table = boto3.resource("dynamodb", region_name="us-east-1").Table(PERMISSIONS_TABLE_NAME)
    seed_tenant_system_sets(perms_table, TENANT, is_default=False)
    boto3.resource("dynamodb", region_name="us-east-1").Table(USERS_TABLE_NAME).put_item(
        Item={
            "PK": f"USER#{USER_SUB}",
            "SK": f"MEMBERSHIP#TENANT#{TENANT}",
            "tenant_id": TENANT,
            "role": "viewer",
            "status": "active",
        }
    )
    assert "assets:read" in _token_scopes(USER_SUB)
    assert "collections:create" not in _token_scopes(USER_SUB)

    repo = PermissionsRepository(PERMISSIONS_TABLE_NAME)
    worker = _load_worker()
    viewer_set = repo.get_permission_set(TENANT, SYSTEM_VIEWER_ID)
    perms_table.update_item(
        Key={"PK": f"TENANT#{TENANT}#PS#{SYSTEM_VIEWER_ID}", "SK": "METADATA"},
        UpdateExpression="SET #p = :p",
        ExpressionAttributeNames={"#p": "permissions"},
        ExpressionAttributeValues={":p": {**viewer_set.permissions, "collections:create": True}},
    )
    worker.handler(
        {
            "source": "media-lake.permissions",
            "detail-type": "PermissionSetUpdated",
            "detail": {"tenant_id": TENANT, "permission_set_id": SYSTEM_VIEWER_ID},
        },
        MagicMock(),
    )

    assert "collections:create" in _token_scopes(USER_SUB)

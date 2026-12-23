"""Who a pipeline node's collections call acts as (design: pipeline-run-as).

Three layers, each tested where it decides:

- ``resolve_pipeline_actor``: the order (the run's starter, the run-as, the pipeline itself),
  what is refused, and that a failed lookup is a dependency fault and never another actor.
  The run-as is the one on the pipeline's own row, read on every call;
- ``IAMStrategy``: only a verified pipeline role on a collections route gets an actor, the
  permissions are the ceiling narrowed to the actor's, and a header naming a person is
  still refused;
- ``collection_authz.caller_for`` and ``PolicyGenerator``: what the edge decides over and
  what Collections is told.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from caller_binding import CallerBinding, binding_from_tags
from collection_access import SERVICE_PUBLIC_LEVEL, effective_access
from collection_authz import caller_for
from identity_proof import VerifiedCaller
from models import AuthStrategy, Decision, InvalidSignatureError, Principal, PrincipalType
from pipeline_actor import (
    ACTOR_SERVICE,
    ACTOR_TEAM,
    ACTOR_USER,
    EXECUTION_ID_HEADER,
    default_run_as_lookup,
    is_collections_route,
    resolve_pipeline_actor,
)
from policy_generator import PolicyGenerator
from strategies.gateway_client_strategy import DependencyError
from strategies.iam_strategy import IAMStrategy

TENANT = "t1"
PIPELINE = "pipe-1"
ACCOUNT = "123456789012"
CEILING = [
    "assets:read",
    "collections:read",
    "collections:update",
    "collections:delete",
    "collections.items:add",
]


def _perm_rows(**by_principal):
    """RESOLVED_PERMISSIONS rows: ``user_u1=[...]``, ``team_news=[...]``, ``role_editor=[...]``."""
    rows = []
    for name, perms in by_principal.items():
        kind, _, ident = name.partition("_")
        rows.append(
            {
                "PK": f"TENANT#{TENANT}#{kind.upper()}#{ident}",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": list(perms),
            }
        )
    return rows


class _World:
    """The stores the actor is resolved from."""

    def __init__(self):
        self.executions: dict[str, dict] = {}
        #: Pipeline rows as far as the run-as goes. A pipeline with no entry has no row.
        self.pipelines: dict[str, dict] = {PIPELINE: {"pipeline_id": PIPELINE}}
        self.roles: dict[str, str | None] = {"u1": "editor", "u2": "viewer"}
        self.teams: dict[str, list[str]] = {"u1": ["news"]}
        self.rows = _perm_rows(
            user_u1=["collections:read", "collections:update"],
            role_editor=["collections.items:add", "assets:read"],
            team_news=["collections:delete"],
            user_u2=["collections:read"],
            role_viewer=[],
            team_sport=["collections:read", "collections.items:add"],
        )
        self.tenant_status = "active"
        self.fail: set[str] = set()
        self.calls: list[str] = []

    def execution_lookup(self, tenant_id, execution_id):
        self.calls.append("execution")
        if "execution" in self.fail:
            raise RuntimeError("throttled")
        assert tenant_id == TENANT
        return self.executions.get(execution_id)

    def run_as_lookup(self, tenant_id, pipeline_id):
        self.calls.append("run_as")
        if "run_as" in self.fail:
            raise RuntimeError("throttled")
        assert tenant_id == TENANT
        return self.pipelines.get(pipeline_id)

    def set_run_as(self, kind="", ident="", pipeline_id=PIPELINE):
        """Store a run-as on the pipeline's row, as the Pipelines API does at save."""
        row = {"pipeline_id": pipeline_id}
        if kind:
            row["run_as_kind"] = kind
        if ident:
            row["run_as_id"] = ident
        self.pipelines[pipeline_id] = row

    def member_role(self, tenant_id, user_id):
        self.calls.append("role")
        if "role" in self.fail:
            raise RuntimeError("throttled")
        return self.roles.get(user_id)

    def user_teams(self, tenant_id, user_id):
        self.calls.append("teams")
        if "teams" in self.fail:
            raise RuntimeError("throttled")
        return self.teams.get(user_id, [])

    def read(self, keys):
        self.calls.append("read")
        if "read" in self.fail:
            raise RuntimeError("throttled")
        wanted = set(keys)
        config = {"PK": f"TENANT#{TENANT}", "SK": "CONFIG", "status": self.tenant_status}
        return [r for r in [config, *self.rows] if (r["PK"], r["SK"]) in wanted]

    def resolve(self, *, execution_id="", run_as_kind="", run_as_id="", pipeline_id=PIPELINE):
        self.set_run_as(run_as_kind, run_as_id, pipeline_id)
        return self.resolve_stored(execution_id=execution_id, pipeline_id=pipeline_id)

    def resolve_stored(self, *, execution_id="", pipeline_id=PIPELINE):
        return resolve_pipeline_actor(
            tenant_id=TENANT,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            execution_lookup=self.execution_lookup,
            run_as_lookup=self.run_as_lookup,
            member_role=self.member_role,
            user_teams=self.user_teams,
            read=self.read,
        )


@pytest.fixture
def world():
    w = _World()
    w.executions["e-person"] = {
        "pipeline_id": PIPELINE,
        "status": "running",
        "started_by_user_id": "u1",
    }
    w.executions["e-event"] = {"pipeline_id": PIPELINE, "status": "running"}
    return w


class TestTheOrder:
    def test_a_run_a_person_started_acts_as_that_person(self, world):
        actor = world.resolve(execution_id="e-person")
        assert (actor.kind, actor.user_id, actor.source) == (ACTOR_USER, "u1", "run")
        assert actor.teams == ("news",)
        # the person's own, their role's and their team's permissions, read now
        assert set(actor.permissions) == {
            "collections:read",
            "collections:update",
            "collections.items:add",
            "assets:read",
            "collections:delete",
        }

    def test_the_starter_wins_over_a_run_as(self, world):
        actor = world.resolve(execution_id="e-person", run_as_kind="user", run_as_id="u2")
        assert (actor.user_id, actor.source) == ("u1", "run")
        # and the pipeline's row is not read for it
        assert "run_as" not in world.calls

    def test_a_run_nobody_started_acts_as_the_run_as_user(self, world):
        actor = world.resolve(execution_id="e-event", run_as_kind="user", run_as_id="u2")
        assert (actor.kind, actor.user_id, actor.source) == (ACTOR_USER, "u2", "run_as")
        assert actor.permissions == ("collections:read",)

    def test_or_as_the_run_as_team(self, world):
        actor = world.resolve(execution_id="e-event", run_as_kind="team", run_as_id="sport")
        assert (actor.kind, actor.team_id, actor.teams) == (ACTOR_TEAM, "sport", ("sport",))
        assert actor.user_id == ""
        assert set(actor.permissions) == {"collections:read", "collections.items:add"}

    def test_with_neither_it_acts_as_itself(self, world):
        actor = world.resolve(execution_id="e-event")
        assert actor.kind == ACTOR_SERVICE and actor.is_service
        assert actor.permissions == () and actor.user_id == "" and actor.teams == ()

    @pytest.mark.parametrize("execution_id", ["", "e-not-recorded-yet"])
    def test_no_named_run_or_no_record_falls_to_the_run_as_then_itself(self, world, execution_id):
        assert world.resolve(execution_id=execution_id).kind == ACTOR_SERVICE
        actor = world.resolve(execution_id=execution_id, run_as_kind="user", run_as_id="u2")
        assert (actor.user_id, actor.source) == ("u2", "run_as")


class TestTheRunAsIsTheRowsOwn:
    def test_a_change_takes_effect_on_the_next_call(self, world):
        assert world.resolve_stored(execution_id="e-event").kind == ACTOR_SERVICE
        world.set_run_as("user", "u2")
        assert world.resolve_stored(execution_id="e-event").user_id == "u2"
        world.set_run_as("team", "sport")
        assert world.resolve_stored(execution_id="e-event").team_id == "sport"
        world.set_run_as()
        assert world.resolve_stored(execution_id="e-event").kind == ACTOR_SERVICE
        # read once per call, never remembered
        assert world.calls.count("run_as") == 4

    def test_a_pipeline_with_no_row_is_refused_never_read_as_no_run_as(self, world):
        del world.pipelines[PIPELINE]
        with pytest.raises(InvalidSignatureError, match="does not exist"):
            world.resolve_stored(execution_id="e-event")

    def test_the_read_is_one_consistent_get_of_the_run_as_attributes(self):
        table = MagicMock()
        table.get_item.return_value = {"Item": {"pipeline_id": PIPELINE, "run_as_kind": "user"}}
        resource = MagicMock()
        resource.Table.return_value = table
        with (
            patch.dict("os.environ", {"PIPELINES_TABLE_NAME": "pipelines"}, clear=False),
            patch("strategies.gateway_client_strategy._dynamodb", return_value=resource),
        ):
            row = default_run_as_lookup(TENANT, PIPELINE)
        assert row == {"pipeline_id": PIPELINE, "run_as_kind": "user"}
        resource.Table.assert_called_once_with("pipelines")
        table.get_item.assert_called_once_with(
            Key={"PK": f"TENANT#{TENANT}", "SK": f"PIPELINE#{PIPELINE}"},
            ProjectionExpression="pipeline_id, run_as_kind, run_as_id",
            ConsistentRead=True,
        )

    def test_no_item_is_no_row(self):
        table = MagicMock()
        table.get_item.return_value = {}
        resource = MagicMock()
        resource.Table.return_value = table
        with (
            patch.dict("os.environ", {"PIPELINES_TABLE_NAME": "pipelines"}, clear=False),
            patch("strategies.gateway_client_strategy._dynamodb", return_value=resource),
        ):
            assert default_run_as_lookup(TENANT, PIPELINE) is None

    def test_a_missing_table_name_is_a_fault_not_no_run_as(self):
        with patch.dict("os.environ", {"PIPELINES_TABLE_NAME": ""}, clear=False):
            with pytest.raises(RuntimeError, match="PIPELINES_TABLE_NAME"):
                default_run_as_lookup(TENANT, PIPELINE)


class TestWhatIsRefused:
    def test_a_run_of_another_pipeline(self, world):
        with pytest.raises(InvalidSignatureError, match="does not belong"):
            world.resolve(execution_id="e-person", pipeline_id="pipe-2")
        with pytest.raises(InvalidSignatureError, match="does not belong"):
            world.resolve(execution_id="e-event", pipeline_id="pipe-2")

    @pytest.mark.parametrize("status", ["succeeded", "failed", "timed_out", "aborted", "CACHED"])
    def test_a_person_started_run_that_has_ended(self, world, status):
        world.executions["e-person"]["status"] = status
        with pytest.raises(InvalidSignatureError, match="ended"):
            world.resolve(execution_id="e-person")

    def test_a_starter_on_a_record_that_names_no_pipeline(self, world):
        world.executions["e-person"].pop("pipeline_id")
        with pytest.raises(InvalidSignatureError):
            world.resolve(execution_id="e-person")

    @pytest.mark.parametrize("execution_id", ["a b", "x" * 300, "#TENANT", "e/../x"])
    def test_a_run_id_that_is_not_an_id(self, world, execution_id):
        with pytest.raises(InvalidSignatureError):
            world.resolve(execution_id=execution_id)
        assert world.calls == []

    @pytest.mark.parametrize(
        ("kind", "ident"),
        [("user", ""), ("", "u2"), ("admin", "u2"), ("service", "x"), ("team", "a b")],
    )
    def test_half_or_unknown_run_as_is_never_read_as_none(self, world, kind, ident):
        with pytest.raises(InvalidSignatureError, match="run-as"):
            world.resolve(execution_id="e-event", run_as_kind=kind, run_as_id=ident)


class TestAccessIsReadNow:
    def test_a_person_who_left_the_tenant_has_no_permissions(self, world):
        world.roles["u1"] = None
        actor = world.resolve(execution_id="e-person")
        # still that person, with nothing: denied, never decided as the pipeline itself
        assert (actor.kind, actor.user_id, actor.permissions, actor.teams) == (
            ACTOR_USER,
            "u1",
            (),
            (),
        )
        assert "teams" not in world.calls

    def test_a_suspended_tenant_gives_nothing(self, world):
        world.tenant_status = "suspended"
        assert world.resolve(execution_id="e-person").permissions == ()
        team = world.resolve(execution_id="e-event", run_as_kind="team", run_as_id="sport")
        assert team.permissions == ()

    def test_a_team_that_no_longer_exists_gives_nothing(self, world):
        actor = world.resolve(execution_id="e-event", run_as_kind="team", run_as_id="gone")
        assert actor.kind == ACTOR_TEAM and actor.permissions == ()

    def test_a_team_the_person_left_no_longer_counts(self, world):
        world.teams["u1"] = []
        assert "collections:delete" not in world.resolve(execution_id="e-person").permissions


class TestALookupThatFails:
    @pytest.mark.parametrize("what", ["execution", "role", "teams", "read"])
    def test_is_a_dependency_fault_for_a_person(self, world, what):
        world.fail.add(what)
        with pytest.raises(DependencyError):
            world.resolve(execution_id="e-person", run_as_kind="user", run_as_id="u2")

    def test_is_a_dependency_fault_for_a_team(self, world):
        world.fail.add("read")
        with pytest.raises(DependencyError):
            world.resolve(run_as_kind="team", run_as_id="sport")

    def test_a_failed_run_lookup_never_falls_to_the_pipeline_itself(self, world):
        world.fail.add("execution")
        with pytest.raises(DependencyError):
            world.resolve(execution_id="e-person")

    def test_a_failed_run_as_lookup_never_falls_to_the_pipeline_itself(self, world):
        world.fail.add("run_as")
        with pytest.raises(DependencyError):
            world.resolve(execution_id="e-event", run_as_kind="user", run_as_id="u2")
        with pytest.raises(DependencyError):
            world.resolve(execution_id="e-event")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("collections", True),
        ("collections/c1", True),
        ("collections/c1/items/ASSET%23a", True),
        ("/Collections/c1", True),
        ("assets/a1", False),
        ("collection-types/t1", False),
        ("collectionsx/c1", False),
        ("", False),
    ],
)
def test_only_collections_routes_resolve_an_actor(path, expected):
    assert is_collections_route(path) is expected


# --------------------------------------------------------------------------- binding


def _tags(**extra):
    base = {
        "media_lake_resource_prefix": "ml2",
        "media_lake_env": "dev",
        "ManagedBy": "PipelineProvisioner",
        "TenantId": TENANT,
        "PipelineId": PIPELINE,
    }
    return {**base, **extra}


class TestTheRolesTags:
    def _bind(self, tags):
        return binding_from_tags("role", tags, resource_prefix="ml2", environment="dev")

    @pytest.mark.parametrize(
        "extra",
        [
            {},
            {"RunAsKind": "team", "RunAsId": "news"},
            {"ResourceType": "live-source-pipeline-role", "RunAsKind": "user", "RunAsId": "u2"},
        ],
    )
    def test_a_role_names_its_pipeline_and_never_a_run_as(self, extra):
        """The run-as is on the pipeline's row. A tag that looks like one changes nothing."""
        binding = self._bind(_tags(**extra))
        assert (binding.tenant_id, binding.pipeline_id) == (TENANT, PIPELINE)
        assert not hasattr(binding, "run_as_kind") and not hasattr(binding, "run_as_id")


# --------------------------------------------------------------------------- strategy


class _Verifier:
    def verify(self, proof, *, audience):
        return VerifiedCaller(
            account_id=ACCOUNT,
            arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/ml2-dev-pipe-role-x/s",
            role_name="ml2-dev-pipe-role-x",
            session_name="s",
        )


class _Bindings:
    def __init__(self, binding):
        self.binding = binding

    def resolve(self, caller):
        return self.binding


def _binding(**kw):
    return CallerBinding(
        role_name="ml2-dev-pipe-role-x",
        service_ids=("pipeline-node",),
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        **kw,
    )


def _arn(path, method="GET"):
    return f"arn:aws:execute-api:us-east-1:{ACCOUNT}:api123/v1/{method}/{path}"


def _authenticate(world, binding, *, path="collections/c1", headers=None):
    with patch.dict("os.environ", {"AUTH_TABLE_NAME": "auth"}, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            strategy = IAMStrategy(
                verifier=_Verifier(),
                bindings=_Bindings(binding),
                execution_lookup=world.execution_lookup,
                run_as_lookup=world.run_as_lookup,
                member_role=world.member_role,
                user_teams=world.user_teams,
                access_read=world.read,
            )
    strategy._validate_rate_limit = lambda *_a, **_k: None
    identity = MagicMock(
        service_id="pipeline-node",
        allowed_actions=list(CEILING),
        rate_limit={"requestsPerMinute": 1000},
        requires_on_behalf_of=False,
        allow_on_behalf_of=False,
    )
    sent = {
        "authorization": "AWS4-HMAC-SHA256 Credential=AKIA/x, SignedHeaders=host, Signature=x",
        "x-ml-identity-proof": "Action=GetCallerIdentity",
        "host": "api123.execute-api.us-east-1.amazonaws.com",
        **(headers or {}),
    }
    with patch.object(strategy, "_get_service_identity", return_value=identity):
        return asyncio.run(
            strategy.authenticate(
                sent, request_context={"accountId": ACCOUNT}, method_arn=_arn(path)
            )
        )


class TestTheStrategy:
    def test_a_person_started_run_narrows_the_ceiling_to_that_person(self, world):
        principal = _authenticate(world, _binding(), headers={EXECUTION_ID_HEADER: "e-person"})
        assert principal.principal_type == PrincipalType.SERVICE
        assert principal.principal_id == "pipeline-node"
        # u1 holds every ceiling entry through self, role or team
        assert set(principal.permissions) == set(CEILING)
        assert principal.teams == ["news"]
        assert principal.metadata["on_behalf_of"]["user_id"] == "u1"
        assert principal.metadata["on_behalf_of"]["admin"] is False
        assert principal.metadata["pipeline_actor"] == {
            "kind": "user",
            "user_id": "u1",
            "team_id": "",
            "source": "run",
        }

    def test_a_run_as_user_gets_only_what_they_hold(self, world):
        world.set_run_as("user", "u2")
        principal = _authenticate(world, _binding(), headers={EXECUTION_ID_HEADER: "e-event"})
        assert principal.permissions == ["collections:read"]
        assert principal.metadata["on_behalf_of"]["user_id"] == "u2"

    def test_an_actor_who_holds_the_wildcard_gets_the_ceiling_and_no_more(self, world):
        world.rows += _perm_rows(user_root=["*:*"])
        world.roles["root"] = "admin"
        world.set_run_as("user", "root")
        principal = _authenticate(world, _binding())
        assert set(principal.permissions) == set(CEILING)
        assert "collections:admin" not in principal.permissions

    def test_a_run_as_team_names_no_person(self, world):
        world.set_run_as("team", "sport")
        principal = _authenticate(world, _binding())
        assert set(principal.permissions) == {"collections:read", "collections.items:add"}
        assert principal.teams == ["sport"]
        assert principal.metadata["on_behalf_of"] is None
        assert principal.metadata["pipeline_actor"]["kind"] == "team"
        assert principal.metadata["pipeline_actor"]["team_id"] == "sport"

    def test_the_pipeline_itself_keeps_the_ceiling(self, world):
        principal = _authenticate(world, _binding(), headers={EXECUTION_ID_HEADER: "e-event"})
        assert principal.permissions == CEILING
        assert principal.teams == [] and principal.metadata["on_behalf_of"] is None
        assert principal.metadata["pipeline_actor"]["kind"] == "service"

    def test_another_route_is_decided_as_it_always_was(self, world):
        world.set_run_as("user", "u2")
        principal = _authenticate(
            world,
            _binding(),
            path="assets/a1",
            headers={EXECUTION_ID_HEADER: "e-person"},
        )
        assert principal.permissions == CEILING
        assert principal.metadata["pipeline_actor"] is None
        assert principal.metadata["on_behalf_of"] is None
        assert world.calls == []

    def test_a_header_naming_a_person_is_still_refused(self, world):
        with pytest.raises(InvalidSignatureError, match="may not act on behalf"):
            _authenticate(
                world,
                _binding(),
                headers={EXECUTION_ID_HEADER: "e-event", "x-on-behalf-of-user": "u1"},
            )

    def test_a_run_of_another_pipeline_is_refused(self, world):
        world.executions["e-other"] = {
            "pipeline_id": "pipe-2",
            "status": "running",
            "started_by_user_id": "u1",
        }
        with pytest.raises(InvalidSignatureError):
            _authenticate(world, _binding(), headers={EXECUTION_ID_HEADER: "e-other"})

    def test_a_failed_lookup_is_a_dependency_fault(self, world):
        world.fail.add("execution")
        with pytest.raises(DependencyError):
            _authenticate(world, _binding(), headers={EXECUTION_ID_HEADER: "e-person"})

    def test_a_caller_with_no_identity_proof_is_refused_before_any_actor_is_read(self, world):
        """No proof, no pipeline that can be trusted: the call is refused, and nothing
        about the run or its run-as is looked up."""
        with pytest.raises(InvalidSignatureError):
            world.set_run_as("user", "u2")
            _authenticate(
                world,
                _binding(),
                headers={
                    "x-ml-identity-proof": "",
                    "x-source-service": "pipeline-node",
                    "x-tenant-id": TENANT,
                    EXECUTION_ID_HEADER: "e-person",
                },
            )
        assert world.calls == []

    def test_a_platform_role_bound_to_the_node_identity_gets_no_actor(self, world):
        binding = CallerBinding(role_name="r", service_ids=("pipeline-node",))
        principal = _authenticate(
            world, binding, headers={"x-tenant-id": TENANT, EXECUTION_ID_HEADER: "e-person"}
        )
        assert principal.metadata["pipeline_actor"] is None


# --------------------------------------------------------------------------- edge + context


def _principal(actor=None, *, on_behalf_of=None, teams=(), kind=PrincipalType.SERVICE, perms=()):
    return Principal(
        principalType=kind,
        principalId="pipeline-node" if kind == PrincipalType.SERVICE else "u9",
        tenantId=TENANT,
        teams=list(teams),
        permissions=list(perms),
        authStrategy=AuthStrategy.IAM if kind == PrincipalType.SERVICE else AuthStrategy.JWT,
        metadata={"pipeline_actor": actor, "on_behalf_of": on_behalf_of},
    )


def _rows(tenant_level=None, owner=None):
    return [
        {
            "id": "c1",
            "status": "active",
            "owner": owner or {"kind": "user", "id": "u-owner"},
            "parent_id": None,
            "inherit": False,
            "grants": {
                "users": {},
                "teams": {},
                "tenant": {"level": tenant_level} if tenant_level else {},
            },
            "tenant_id": TENANT,
        }
    ]


def _level(caller, rows):
    now = datetime(2026, 12, 14, tzinfo=UTC)
    return effective_access(caller, rows, now, tenant_wide_allowed=True)


class TestTheEdgeCaller:
    def test_the_pipeline_itself_is_the_service_caller(self):
        caller = caller_for(_principal({"kind": "service"}, perms=["collections:admin"]))
        assert caller == {
            "user_id": "",
            "tenant_id": TENANT,
            "is_tenant_admin": False,
            "team_roles": {},
            "is_service": True,
        }
        assert _level(caller, _rows("viewer")).level == SERVICE_PUBLIC_LEVEL
        assert _level(caller, _rows()).level.name == "NONE"

    def test_a_run_as_team_is_a_member_of_that_team(self):
        caller = caller_for(_principal({"kind": "team", "team_id": "news"}, teams=["news"]))
        assert caller["user_id"] == "team:news" and caller["team_roles"] == {"news": "member"}
        assert caller["is_tenant_admin"] is False and "is_service" not in caller
        owned = _rows(owner={"kind": "team", "id": "news"})
        assert _level(caller, owned).level.name == "EDITOR"
        assert _level(caller, owned).can_delete is False
        assert _level(caller, _rows()).level.name == "NONE"

    def test_a_person_is_decided_as_that_person(self):
        principal = _principal(
            {"kind": "user", "user_id": "u1"}, on_behalf_of={"user_id": "u1"}, teams=["news"]
        )
        caller = caller_for(principal)
        assert caller["user_id"] == "u1" and caller["team_roles"] == {"news": "member"}
        assert "is_service" not in caller
        assert _level(caller, _rows(owner={"kind": "user", "id": "u1"})).level.name == "OWNER"

    def test_a_service_with_no_actor_reaches_nothing_as_before(self):
        caller = caller_for(_principal(None))
        assert caller["user_id"] == "" and "is_service" not in caller
        assert _level(caller, _rows("editor")).level.name == "NONE"

    def test_a_user_principal_can_never_be_the_service(self):
        caller = caller_for(_principal({"kind": "service"}, kind=PrincipalType.USER))
        assert caller["user_id"] == "u9" and "is_service" not in caller


class TestWhatCollectionsIsTold:
    def _context(self, principal):
        response = PolicyGenerator.generate(
            principal, _arn("collections/c1"), Decision.ALLOW, correlation_id="c"
        )
        return response.context

    @pytest.mark.parametrize("kind", ["user", "team", "service"])
    def test_the_actor_kind_is_forwarded(self, kind):
        assert self._context(_principal({"kind": kind}))["actorKind"] == kind

    def test_no_actor_or_an_unknown_one_forwards_nothing(self):
        assert self._context(_principal(None))["actorKind"] == ""
        assert self._context(_principal({"kind": "admin"}))["actorKind"] == ""

    def test_a_user_principal_never_forwards_one(self):
        principal = _principal({"kind": "service"}, kind=PrincipalType.USER)
        assert self._context(principal)["actorKind"] == ""

    def test_a_person_is_named_and_a_team_is_listed(self):
        person = _principal({"kind": "user"}, on_behalf_of={"user_id": "u1"}, teams=["news"])
        assert self._context(person)["userId"] == "u1"
        team = _principal({"kind": "team", "team_id": "news"}, teams=["news"])
        context = self._context(team)
        assert context["userId"] == "" and context["teams"] == "news"

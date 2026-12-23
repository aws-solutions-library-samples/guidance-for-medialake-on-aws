"""A pipeline's run-as through the API (design: pipeline-run-as).

Setting it lends a person's or a team's collection access to the pipeline, so these tests
are about who may: set it, keep changing the pipeline while it is set, and clear it. The
rule itself is unit-tested in ``domain/test_run_as.py``; here it is checked where it is
enforced, on rows in a moto table.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest

from .test_api_routes import (  # noqa: F401 - ``app`` is the fixture these tests use
    HAS_MOTO,
    PIPELINES_TABLE,
    TENANT_ID,
    _make_event,
    _sample_create_body,
    app,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

ALICE = "user-alice"
BOB = "user-bob"

_ROUTE_MODULES = ("create_pipeline", "get_pipeline", "update_pipeline", "delete_pipeline")


class _Ctx:
    """A request context: a person, optionally a tenant admin, optionally an API key."""

    tenant_id = TENANT_ID
    raw_claims: dict = {}

    def __init__(self, user_id=ALICE, *, admin=False, principal_type="user", teams=()):
        self.user_id = user_id
        self.is_admin = admin
        self.principal_type = principal_type
        self.teams = list(teams)


def _resolve(app, event, ctx=None, *, team_admin=None):  # noqa: F811 - the fixture
    """Resolve ``event`` as ``ctx``. ``team_admin`` answers the Teams admin lookup:
    a dict of team id to True/False, where a missing team is "could not be confirmed"."""
    ctx = ctx or _Ctx()
    asked: list[tuple[str, str]] = []

    def lookup(tenant_id, user_id, team_id, **_kw):
        asked.append((user_id, team_id))
        return (team_admin or {}).get(team_id)

    patches = [patch("shared_utilities.get_current_context", return_value=ctx)]
    patches += [
        patch(f"pipelines.api.routes.{name}.get_current_context", return_value=ctx)
        for name in _ROUTE_MODULES
    ]
    patches += [
        patch("shared_utilities.events.publish_event"),
        patch("infra.teams_gateway.team_admin_check", side_effect=lookup),
    ]
    for p in patches:
        p.start()
    try:
        response = app.resolve(event, {})
    finally:
        for p in reversed(patches):
            p.stop()
    body = response.get("body") or "{}"
    return {
        "statusCode": response.get("statusCode", 200),
        "body": json.loads(body) if isinstance(body, str) else body,
        "asked": asked,
    }


def _create(app, ctx=None, **overrides):  # noqa: F811
    result = _resolve(
        app, _make_event("POST", "/pipelines", body=_sample_create_body(**overrides)), ctx
    )
    assert result["statusCode"] == 201, result["body"]
    return result["body"]["data"]["pipelineId"]


def _patch(app, pipeline_id, body, ctx=None, **kw):  # noqa: F811
    return _resolve(app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body=body), ctx, **kw)


def _row(pipeline_id):
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
    return table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{pipeline_id}"})[
        "Item"
    ]


def _run_as(pipeline_id):
    row = _row(pipeline_id)
    return row.get("run_as_kind"), row.get("run_as_id")


def _new_steps():
    return {
        "nodes": [
            {
                "instance_id": "n_new1",
                "node_type": "action-new",
                "alias": "new_action",
                "category": "media_processing",
                "execution_pattern": "lambda",
            }
        ],
        "edges": [],
        "settings": {"auto_start": False, "retry_attempts": 2, "timeout": 1800},
    }


class TestSettingIt:
    def test_a_person_may_run_a_pipeline_as_themselves(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        assert result["statusCode"] == 200, result["body"]
        assert "run_as" in result["body"]["data"]["updatedFields"]
        assert _run_as(pipeline_id) == ("user", ALICE)
        assert _row(pipeline_id)["run_as_set_by"] == ALICE

    def test_a_person_may_not_run_it_as_someone_else(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": BOB}})
        assert result["statusCode"] == 403
        assert "PIPE_RUN_AS_DENIED" in json.dumps(result["body"])
        assert _run_as(pipeline_id) == (None, None)

    def test_a_tenant_admin_may_name_anyone(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(
            app, pipeline_id, {"runAs": {"kind": "user", "id": BOB}}, _Ctx("user-root", admin=True)
        )
        assert result["statusCode"] == 200, result["body"]
        assert _run_as(pipeline_id) == ("user", BOB)
        assert _row(pipeline_id)["run_as_set_by"] == "user-root"

    def test_a_team_admin_may_run_it_as_the_team(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(
            app, pipeline_id, {"runAs": {"kind": "team", "id": "news"}}, team_admin={"news": True}
        )
        assert result["statusCode"] == 200, result["body"]
        assert result["asked"] == [(ALICE, "news")]
        assert _run_as(pipeline_id) == ("team", "news")

    @pytest.mark.parametrize("answer", [{"news": False}, {}])
    def test_a_member_or_an_unconfirmed_admin_may_not(self, app, answer):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(
            app,
            pipeline_id,
            {"runAs": {"kind": "team", "id": "news"}},
            _Ctx(teams=["news"]),
            team_admin=answer,
        )
        assert result["statusCode"] == 403
        assert _run_as(pipeline_id) == (None, None)

    def test_an_api_key_with_nobody_behind_it_may_not(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(
            app,
            pipeline_id,
            {"runAs": {"kind": "user", "id": ALICE}},
            _Ctx(ALICE, principal_type="api_key"),
        )
        assert result["statusCode"] == 403
        assert _run_as(pipeline_id) == (None, None)

    @pytest.mark.parametrize(
        "run_as", [{"kind": "admin", "id": ALICE}, {"kind": "user", "id": "a b"}, {"kind": "user"}]
    )
    def test_what_is_not_a_run_as_is_a_400(self, app, run_as):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(app, pipeline_id, {"runAs": run_as})
        assert result["statusCode"] in (400, 422)
        assert _run_as(pipeline_id) == (None, None)

    def test_the_same_value_again_changes_nothing(self, app):  # noqa: F811
        pipeline_id = _create(app)
        _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        # Bob could not SET this, but re-sending what is there is not a change.
        result = _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}}, _Ctx(BOB))
        assert result["statusCode"] == 200
        assert "run_as" not in result["body"]["data"]["updatedFields"]

    def test_omitting_it_leaves_it_alone(self, app):  # noqa: F811
        pipeline_id = _create(app)
        _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        _patch(app, pipeline_id, {"description": "still mine"})
        assert _run_as(pipeline_id) == ("user", ALICE)


class TestWhileItIsSet:
    def _owned_by_alice(self, app):  # noqa: F811
        pipeline_id = _create(app)
        assert (
            _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})["statusCode"] == 200
        )
        return pipeline_id

    def test_someone_else_cannot_change_the_steps(self, app):  # noqa: F811
        pipeline_id = self._owned_by_alice(app)
        result = _patch(app, pipeline_id, {"configuration": _new_steps()}, _Ctx(BOB))
        assert result["statusCode"] == 403
        assert "PIPE_RUN_AS_DENIED" in json.dumps(result["body"])
        assert int(_row(pipeline_id)["current_version"]) == 1

    def test_the_run_as_user_and_a_tenant_admin_can(self, app):  # noqa: F811
        pipeline_id = self._owned_by_alice(app)
        assert _patch(app, pipeline_id, {"configuration": _new_steps()})["statusCode"] == 200
        again = _new_steps()
        again["settings"]["timeout"] = 900
        result = _patch(app, pipeline_id, {"configuration": again}, _Ctx("user-root", admin=True))
        assert result["statusCode"] == 200, result["body"]
        assert _run_as(pipeline_id) == ("user", ALICE)

    def test_someone_else_can_still_rename_it(self, app):  # noqa: F811
        """A name, a description and tags change nothing the pipeline does."""
        pipeline_id = self._owned_by_alice(app)
        result = _patch(app, pipeline_id, {"name": "renamed-by-bob"}, _Ctx(BOB))
        assert result["statusCode"] == 200, result["body"]

    def test_anyone_who_may_edit_can_clear_it(self, app):  # noqa: F811
        pipeline_id = self._owned_by_alice(app)
        result = _patch(app, pipeline_id, {"runAs": None}, _Ctx(BOB))
        assert result["statusCode"] == 200, result["body"]
        row = _row(pipeline_id)
        assert "run_as_kind" not in row and "run_as_id" not in row and "run_as_set_by" not in row

    def test_clearing_it_in_the_same_request_lifts_the_guard(self, app):  # noqa: F811
        pipeline_id = self._owned_by_alice(app)
        result = _patch(app, pipeline_id, {"runAs": None, "configuration": _new_steps()}, _Ctx(BOB))
        assert result["statusCode"] == 200, result["body"]
        assert _run_as(pipeline_id) == (None, None)

    def test_someone_else_cannot_take_it_over_in_the_same_request_as_an_edit(self, app):  # noqa: F811
        pipeline_id = self._owned_by_alice(app)
        result = _patch(
            app,
            pipeline_id,
            {"runAs": {"kind": "user", "id": ALICE}, "configuration": _new_steps()},
            _Ctx(BOB),
        )
        assert result["statusCode"] == 403
        assert int(_row(pipeline_id)["current_version"]) == 1

    def test_a_team_run_as_asks_teams_about_the_editor(self, app):  # noqa: F811
        pipeline_id = _create(app)
        _patch(
            app, pipeline_id, {"runAs": {"kind": "team", "id": "news"}}, team_admin={"news": True}
        )
        refused = _patch(
            app, pipeline_id, {"configuration": _new_steps()}, _Ctx(BOB), team_admin={"news": False}
        )
        assert refused["statusCode"] == 403 and refused["asked"] == [(BOB, "news")]
        allowed = _patch(
            app, pipeline_id, {"configuration": _new_steps()}, _Ctx(BOB), team_admin={"news": True}
        )
        assert allowed["statusCode"] == 200, allowed["body"]


class TestASaveIsTheWholeChange:
    """The run-as lives on the pipeline's row, which the authorizer reads on every call.
    So a save that commits is the change: nothing is copied, synced or waited for."""

    def test_setting_it_puts_it_on_the_row(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        assert result["statusCode"] == 200, result["body"]
        assert _run_as(pipeline_id) == ("user", ALICE)
        assert "runAsSync" not in result["body"]["data"]

    def test_clearing_it_removes_it_from_the_row(self, app):  # noqa: F811
        """Removed, not blanked: the authorizer reads a missing pair as "no run-as" and
        refuses half a pair."""
        pipeline_id = _create(app)
        _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        result = _patch(app, pipeline_id, {"runAs": None}, _Ctx(BOB))
        assert result["statusCode"] == 200, result["body"]
        row = _row(pipeline_id)
        for attribute in ("run_as_kind", "run_as_id", "run_as_set_by"):
            assert attribute not in row, attribute

    def test_a_refused_change_leaves_the_row_alone(self, app):  # noqa: F811
        pipeline_id = _create(app)
        result = _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": BOB}})
        assert result["statusCode"] == 403
        assert _run_as(pipeline_id) == (None, None)

    def test_the_row_holds_no_second_copy(self, app):  # noqa: F811
        pipeline_id = _create(app)
        _patch(app, pipeline_id, {"runAs": {"kind": "team", "id": "news"}}, _Ctx(admin=True))
        run_as_attributes = {name for name in _row(pipeline_id) if name.startswith("run_as")}
        assert run_as_attributes == {"run_as_kind", "run_as_id", "run_as_set_by"}


class TestWhatAReaderSees:
    def test_run_as_is_one_object_and_null_when_unset(self, app):  # noqa: F811
        pipeline_id = _create(app)
        unset = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))["body"]["data"]
        assert unset["runAs"] is None
        assert "runAsKind" not in unset and "runAsId" not in unset

        _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        data = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))["body"]["data"]
        assert data["runAs"] == {"kind": "user", "id": ALICE}
        assert data["runAsSetBy"] == ALICE

    def test_a_reader_is_told_nothing_about_a_pending_change(self, app):  # noqa: F811
        """There is none: the saved value is the one in force."""
        pipeline_id = _create(app)
        _patch(app, pipeline_id, {"runAs": {"kind": "user", "id": ALICE}})
        data = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))["body"]["data"]
        assert "runAsState" not in data and "runAsOnRole" not in data


def test_a_clone_does_not_carry_the_run_as():
    """Read from the source: a clone is built field by field and names no run-as, so
    cloning a pipeline never copies somebody's lent access to a new owner."""
    import inspect

    from pipelines.api.routes import clone_pipeline

    source = inspect.getsource(clone_pipeline)
    assert "run_as" not in source


@pytest.mark.parametrize(
    ("module", "action"),
    [
        ("manage_versions", "roll this pipeline back"),
        ("manage_aliases", "promote a version of this pipeline"),
        ("redeploy_pipeline", "deploy this pipeline"),
        ("manage_variables", "change this pipeline's variables"),
        ("update_pipeline", "change this pipeline's steps"),
    ],
)
def test_every_route_that_changes_or_deploys_a_pipeline_asks_the_rule(module, action):
    """The routes through which a person changes what a pipeline does, or puts it to work.
    Each must call the one rule; a route added to this list without the call fails here."""
    import importlib
    import inspect

    source = inspect.getsource(importlib.import_module(f"pipelines.api.routes.{module}"))
    assert f'require_run_as_authority(ctx, pipeline, "{action}")' in source

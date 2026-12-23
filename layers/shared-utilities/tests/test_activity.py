"""The semantic activity envelope (shared_utilities.activity).

Covers actor resolution precedence (request context principal over the
declared actor field, reversed for explicit values), label denormalization
from the JWT claims, severity clamping, invalid-declaration tolerance
(the event still publishes, just without a block), and the attachment
points in shared_utilities.events.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.activity import (
    activity_block,
    build_activity,
    context_actor,
)
from shared_utilities.events import outbox_entry, prepare_event, publish_detail, publish_event
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)


@pytest.fixture(autouse=True)
def _clean_context():
    clear_request_context()
    yield
    clear_request_context()


def _user_context(**overrides):
    base = dict(
        tenant_id="t-1",
        user_id="u-1",
        email="jane@example.com",
        raw_claims={"given_name": "Jane", "family_name": "Doe"},
    )
    base.update(overrides)
    set_request_context(RequestContext(**base))


@dataclass
class _Visible:
    team_id: str = ""
    tenant_id: str = ""
    name: str = ""
    created_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "team",
        "resource_id": "team_id",
        "resource_label": "name",
        "actor_id": "created_by",
    }


@dataclass
class _Exempt:
    tenant_id: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamProjected", init=False)
    # Internal projection fact, not user-visible activity.
    activity: ClassVar[None] = None


class TestContextActor:
    def test_user_with_name_claims(self):
        _user_context()
        assert context_actor() == {"id": "user:u-1", "type": "user", "label": "Jane Doe"}

    def test_user_falls_back_to_email_label(self):
        _user_context(raw_claims={})
        assert context_actor()["label"] == "jane@example.com"

    def test_user_label_from_the_authorizer_display_name(self):
        """Behind the custom authorizer the claims are its flat context: ``displayName``."""
        _user_context(raw_claims={"displayName": "Jane Q. Doe", "email": "jane@example.com"})
        assert context_actor() == {"id": "user:u-1", "type": "user", "label": "Jane Q. Doe"}

    def test_service_principal(self):
        set_request_context(
            RequestContext(tenant_id="t-1", principal_type="service", principal_id="pipeline-node")
        )
        assert context_actor() == {
            "id": "service:pipeline-node",
            "type": "service",
            "label": "pipeline-node",
        }

    def test_api_key_principal(self):
        set_request_context(
            RequestContext(tenant_id="t-1", principal_type="api_key", principal_id="key-9")
        )
        assert context_actor()["id"] == "api_key:key-9"

    def test_no_principal_is_none_not_system(self):
        assert context_actor() is None


class TestBuildActivity:
    SPEC = _Visible.activity

    def test_context_actor_wins_over_declared_field(self):
        _user_context()
        block = build_activity(self.SPEC, {"team_id": "tm-1", "name": "Avid", "created_by": "u-9"})
        assert block["actor"]["id"] == "user:u-1"
        assert block["resource"] == {"type": "team", "id": "tm-1", "label": "Avid"}
        assert block["action"] == "created"
        assert block["severity"] == "info"

    def test_field_actor_used_outside_a_request(self):
        block = build_activity(self.SPEC, {"team_id": "tm-1", "created_by": "u-9"})
        assert block["actor"] == {"id": "user:u-9", "type": "user", "label": ""}

    def test_field_actor_keeps_an_already_prefixed_id(self):
        block = build_activity(self.SPEC, {"team_id": "tm-1", "created_by": "service:worker"})
        assert block["actor"] == {"id": "service:worker", "type": "service", "label": ""}

    def test_unresolvable_actor_omits_the_key(self):
        block = build_activity(self.SPEC, {"team_id": "tm-1"})
        assert "actor" not in block

    def test_unknown_severity_clamps_to_info(self):
        block = build_activity({**self.SPEC, "severity": "shocking"}, {"team_id": "tm-1"})
        assert block["severity"] == "info"

    @pytest.mark.parametrize("severity", ["info", "warning", "error", "critical"])
    def test_the_four_severities_pass(self, severity):
        block = build_activity({**self.SPEC, "severity": severity}, {})
        assert block["severity"] == severity

    @pytest.mark.parametrize(
        "broken",
        [
            {"action": "", "resource_type": "team"},
            {"action": "Created", "resource_type": "team"},
            {"action": "created", "resource_type": ""},
            {"action": "created", "resource_type": "Team Thing"},
            {},
        ],
    )
    def test_invalid_declaration_returns_none(self, broken):
        assert build_activity(broken, {}) is None


class TestActivityBlock:
    def test_explicit_actor_wins_over_context(self):
        _user_context()
        block = activity_block(
            "denied",
            "route",
            resource_id="GET /assets",
            severity="warning",
            actor_id="u-9",
            actor_label="Sam",
        )
        assert block["actor"] == {"id": "user:u-9", "type": "user", "label": "Sam"}
        assert block["severity"] == "warning"
        assert block["resource"] == {"type": "route", "id": "GET /assets"}

    def test_without_explicit_actor_uses_context(self):
        _user_context()
        assert activity_block("created", "team")["actor"]["id"] == "user:u-1"

    def test_invalid_action_returns_none(self):
        assert activity_block("", "team") is None


class TestAttachment:
    def test_publish_event_carries_the_block(self):
        _user_context()
        client = MagicMock()
        client.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{}]}
        with (
            patch.dict("os.environ", {"EVENT_BUS_NAME": "bus"}, clear=False),
            patch("shared_utilities.events._get_client", return_value=client),
        ):
            assert publish_event(_Visible(team_id="tm-1", name="Avid", created_by="u-1"))
        import json

        detail = json.loads(client.put_events.call_args[1]["Entries"][0]["Detail"])
        assert detail["activity"]["actor"]["label"] == "Jane Doe"
        assert detail["activity"]["resource"]["label"] == "Avid"

    def test_exempt_event_has_no_block(self):
        _user_context()
        item = prepare_event(_Exempt(tenant_id="t-1"))
        assert '"activity"' not in item.detail_json

    def test_prepare_event_and_outbox_carry_the_block(self):
        _user_context()
        import json

        item = prepare_event(_Visible(team_id="tm-1", name="Avid"))
        assert json.loads(item.detail_json)["activity"]["action"] == "created"
        entry = outbox_entry(_Visible(team_id="tm-1", name="Avid"), event_id="e-1", tenant_id="t-1")
        assert json.loads(entry["detail"])["activity"]["resource"]["id"] == "tm-1"

    def test_publish_detail_takes_a_prebuilt_block(self):
        _user_context()
        client = MagicMock()
        client.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{}]}
        with patch.dict("os.environ", {"EVENT_BUS_NAME": "bus"}, clear=False):
            assert publish_detail(
                "media-lake.teams",
                "TeamCreated",
                {"team_id": "tm-1"},
                client=client,
                activity=activity_block("created", "team", resource_id="tm-1"),
            )
        import json

        detail = json.loads(client.put_events.call_args[1]["Entries"][0]["Detail"])
        assert detail["activity"]["resource"] == {"type": "team", "id": "tm-1"}

    def test_broken_declaration_still_publishes(self):
        @dataclass
        class _Broken:
            tenant_id: str = ""
            source: str = field(default="media-lake.teams", init=False)
            detail_type: str = field(default="TeamBroken", init=False)
            activity: ClassVar[dict] = {"action": "Not Valid", "resource_type": "team"}

        _user_context()
        item = prepare_event(_Broken(tenant_id="t-1"))
        assert '"activity"' not in item.detail_json
        assert item.event_id

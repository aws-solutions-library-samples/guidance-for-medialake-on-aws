"""The agent-launch routes take the acting user from the request context only.

The interceptor no longer stamps X-User-ID / X-User-Groups / X-User-Permissions:
a gateway call's context already carries the user the run acts for
(GatewayClientStrategy). A header with those names is therefore a forgery and
must never decide who launches a workflow.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

TENANT = "t-1"


def test_agent_run_ignores_a_forged_user_header(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    published: list[Any] = []
    seen: list[dict] = []
    repo = MagicMock()
    repo.get.return_value = MagicMock()

    def launch(pipeline, *, user_id, teams, permissions):
        seen.append({"user_id": user_id, "teams": teams, "permissions": permissions})
        return True

    with (
        patch("pipelines.api.routes.agent_run.publish_event", side_effect=published.append),
        patch("pipelines.api.routes.agent_run._get_repository", return_value=repo),
        patch("pipelines.api.routes.agent_run.find_agent_trigger", return_value={"x": 1}),
        patch("pipelines.api.routes.agent_run.can_launch_via_agent", side_effect=launch),
        patch("pipelines.api.routes.agent_run.get_current_context") as ctx,
    ):
        ctx.return_value = MagicMock(
            tenant_id=TENANT, user_id="u-real", teams=["team-a"], permissions=["agents:invoke"]
        )
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        from pipelines.api.routes.agent_run import register_agent_run_route

        app = APIGatewayRestResolver()
        register_agent_run_route(app)
        app.resolve(
            {
                "httpMethod": "POST",
                "path": "/pipelines/p-1/agent-run",
                "headers": {
                    "X-User-ID": "u-forged",
                    "X-User-Groups": "admins",
                    "X-User-Permissions": "*:*",
                },
                "body": json.dumps({"assetId": "a-1"}),
                "requestContext": {"requestId": "r-1"},
            },
            None,
        )
    assert seen == [{"user_id": "u-real", "teams": ["team-a"], "permissions": ["agents:invoke"]}]

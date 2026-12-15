"""A connector whose integration needs a new sign-in is an error in its health."""

from __future__ import annotations

import json

from tests.connectors.api.test_manage_health import S3, TAMS, _data, api  # noqa: F401

LOST = {"state": "lost", "integration_id": "int-box-1", "at": "2026-12-09T10:00:00.000000Z"}


def test_health_reports_an_error_with_a_stable_issue_type(api) -> None:  # noqa: F811
    api.repository.get_connector.return_value = {**TAMS, "authorization": LOST}
    data = _data(api.module.get_connector_health(TAMS["connector_id"]))
    assert data["band"] == "error"
    issue = next(i for i in data["issues"] if i["type"] == "integration_authorization_lost")
    assert issue["since"] == LOST["at"]
    assert "reconnect" in issue["message"].lower()
    # No secret or provider wording on the wire.
    assert "invalid_grant" not in json.dumps(data)


def test_health_is_unchanged_once_the_marker_is_gone(api) -> None:  # noqa: F811
    data = _data(api.module.get_connector_health(S3["connector_id"]))
    assert all(i["type"] != "integration_authorization_lost" for i in data["issues"])

"""DELETE /users/<id> confirmation ergonomics.

The route accepts confirmation BOTH ways a client can reasonably send it —
``?confirm=true`` on the query string or a JSON body ``{"confirm": true}`` —
and refuses with one actionable message naming both forms. A body-less DELETE
must not surface a bare ``confirm: Field required`` validation error that never
mentions the query-string alternative.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure the users API Lambda root is importable the way the Lambda sees it
# (flat: ``from handler import app``, ``from routes import admin_users``).
_users_api_src = str(Path(__file__).resolve().parents[2] / "src" / "users" / "api")
if _users_api_src not in sys.path:
    sys.path.insert(0, _users_api_src)


def _event(query_params=None, body=None):
    return {
        "httpMethod": "DELETE",
        "path": "/users/u-target",
        "resource": "/users/{user_id}",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"user_id": "u-target"},
        "queryStringParameters": query_params,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "default", "sub": "admin-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _resolve(event):
    from routes import admin_users

    service = MagicMock()
    service.delete_user.return_value = 3
    ctx = MagicMock(user_id="admin-1")
    with (
        patch.object(admin_users, "require_tenant_capability", return_value=(ctx, "default")),
        patch.object(admin_users, "_create_service", return_value=service),
    ):
        response = admin_users.app.resolve(event, MagicMock())
    return response, service


class TestDeleteConfirmation:
    def test_query_param_confirm_true_deletes(self):
        response, service = _resolve(_event(query_params={"confirm": "true"}))
        assert response["statusCode"] == 200
        service.delete_user.assert_called_once_with("u-target", "default", deleted_by="admin-1")

    def test_body_confirm_true_still_deletes(self):
        response, service = _resolve(_event(body={"confirm": True}))
        assert response["statusCode"] == 200
        service.delete_user.assert_called_once()

    def test_no_confirmation_is_refused_with_both_forms_named(self):
        response, service = _resolve(_event())
        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        message = json.dumps(body)
        # The refusal must TEACH the caller both accepted forms — the old
        # bare validation error is exactly what sent operators in circles.
        assert "confirm=true" in message
        assert '\\"confirm\\": true' in message or '"confirm": true' in message
        service.delete_user.assert_not_called()

    def test_body_confirm_false_is_refused(self):
        response, service = _resolve(_event(body={"confirm": False}))
        assert response["statusCode"] == 400
        service.delete_user.assert_not_called()

    def test_query_param_garbage_is_not_confirmation(self):
        response, service = _resolve(_event(query_params={"confirm": "nope"}))
        assert response["statusCode"] == 400
        service.delete_user.assert_not_called()

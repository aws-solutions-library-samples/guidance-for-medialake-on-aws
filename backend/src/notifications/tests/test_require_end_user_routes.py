"""Self-service notification routes reject non-user principals.

Drives the REAL notifications Lambda handler (middleware -> route -> guard ->
exception handler) with an API Gateway proxy event whose authorizer context
marks the caller as a SERVICE principal, and asserts every permission-less
self-service route answers 403. A USER principal on the same routes is NOT
rejected by the guard. POST /notifications/send is not a self-service route
(it writes into another member's inbox); its gate is covered in
``test_send_notification.py``.

These routes are permission-less, so the principal TYPE is the only control
standing between the caller and another user's inbox.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ["NOTIFICATIONS_TABLE_NAME"] = "test-notifications"

import boto3
import pytest
from moto import mock_aws

# Import a domain module at top level so ``config`` resolves to the
# notifications-local config.py (pinned by conftest's sys.path order) and is
# cached before ``api.handler`` is imported inside a test — mirrors the other
# notifications suites and avoids ``src/config`` shadowing the bare import.
from utils import dynamodb as _ddb  # noqa: E402,F401

TABLE = "test-notifications"
TENANT = "t-1"


def _event(method: str, path: str, *, principal_type: str, user_id: str = "u-1", body=None):
    authorizer = {
        "tenantId": TENANT,
        "userId": user_id,
        "principalId": user_id if principal_type == "user" else "some-service",
    }
    if principal_type != "user":
        authorizer["principalType"] = principal_type
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {},
        "multiValueHeaders": {},
        "queryStringParameters": None,
        "pathParameters": None,
        "requestContext": {
            "requestId": "test-req",
            "httpMethod": method,
            "path": path,
            "authorizer": authorizer,
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _status(resp) -> int:
    return resp["statusCode"]


# Every permission-less self-service route: (method, path).
SELF_SERVICE_ROUTES = [
    ("GET", "/notifications"),
    ("GET", "/notifications/unread-count"),
    ("GET", "/notifications/summary"),
    ("PATCH", "/notifications/n-1/read"),
    ("PATCH", "/notifications/read-all"),
    ("DELETE", "/notifications"),
    ("DELETE", "/notifications/n-1"),
    ("GET", "/notifications/preferences"),
]


def _make_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class TestNonUserPrincipalsRejected:
    """Both tests run under ``@mock_aws`` so a 403 can only come from the GUARD.

    Without the mock, a non-user principal that slipped past the guard would hit
    real AWS, fail with AccessDenied, and be mapped to 403 by the error handler —
    a false green. That would hide a missing check for an ``api_key`` principal.
    """

    @mock_aws
    @pytest.mark.parametrize("method,path", SELF_SERVICE_ROUTES)
    def test_service_principal_gets_403(self, method, path):
        from api.handler import handler

        _make_table()
        resp = handler(_event(method, path, principal_type="service"), MagicMock())
        assert _status(resp) == 403, f"{method} {path} should 403 a service principal, got {resp}"
        assert "FORBIDDEN" in json.dumps(resp)

    @mock_aws
    @pytest.mark.parametrize("method,path", SELF_SERVICE_ROUTES)
    def test_api_key_principal_also_403(self, method, path):
        # Only a true end user may touch a self-service route; an api_key
        # principal is not an end user either.
        from api.handler import handler

        _make_table()
        resp = handler(_event(method, path, principal_type="api_key"), MagicMock())
        assert _status(resp) == 403, f"{method} {path} should 403 an api_key principal, got {resp}"
        assert "FORBIDDEN" in json.dumps(resp)


class TestEndUserNotRejectedByGuard:
    @mock_aws
    def test_user_read_routes_not_403(self):
        _make_table()
        from api.handler import handler

        for method, path in [
            ("GET", "/notifications"),
            ("GET", "/notifications/unread-count"),
            ("GET", "/notifications/summary"),
            ("GET", "/notifications/preferences"),
        ]:
            resp = handler(_event(method, path, principal_type="user"), MagicMock())
            assert _status(resp) != 403, f"{method} {path} must NOT 403 a real end user: {resp}"
            assert _status(resp) == 200, f"{method} {path} expected 200 for a user, got {resp}"

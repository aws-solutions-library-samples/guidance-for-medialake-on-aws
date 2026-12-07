"""Shared test setup for the Dashboard domain test suite.

The Dashboard Lambda handlers run with ``backend/src/dashboard`` (and
``.../dashboard/api``) as code roots, so they use bare imports like
``from domain.services import resolve_dashboard`` and
``from infra.repositories import DashboardRepository``. This conftest
reproduces that layout at test time by inserting those source directories at
the front of ``sys.path`` and aliasing the ``dashboard.*`` modules under the
bare top-level names, so both import styles point at the same module objects.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("DASHBOARD_TABLE_NAME", "test-dashboard-table")
os.environ.setdefault("EVENT_BUS_NAME", "test-events")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_src = Path(__file__).resolve().parents[2] / "src"
_dashboard_src = _src / "dashboard"
_dashboard_api = _dashboard_src / "api"

for _p in (str(_src), str(_dashboard_src), str(_dashboard_api)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dashboard.domain.events  # noqa: E402,F401
import dashboard.domain.models  # noqa: E402,F401
import dashboard.domain.services  # noqa: E402,F401
import dashboard.infra.repositories  # noqa: E402,F401

_aliases = {
    "domain": "dashboard.domain",
    "domain.models": "dashboard.domain.models",
    "domain.services": "dashboard.domain.services",
    "domain.events": "dashboard.domain.events",
    "infra": "dashboard.infra",
    "infra.repositories": "dashboard.infra.repositories",
}

for _alias, _target in _aliases.items():
    sys.modules.setdefault(_alias, sys.modules[_target])


import boto3  # noqa: E402
import pytest  # noqa: E402
from moto import mock_aws  # noqa: E402

TEST_TENANT_ID = "t-test"
TEST_USER_ID = "u-test"


def _create_dashboard_table(ddb):
    return ddb.create_table(
        TableName=os.environ["DASHBOARD_TABLE_NAME"],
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


@pytest.fixture
def ddb_resource():
    """A mocked DynamoDB resource with the dashboard table created."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_dashboard_table(ddb)
        yield ddb

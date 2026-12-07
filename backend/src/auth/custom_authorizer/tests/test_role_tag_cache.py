"""Role tags survive an IAM burst (service-caller-proof design, section 9).

A full connector sync (thousands of calls in minutes) scales the authorizer
out; when every new container called iam:ListRoleTags, some calls answered
503 "role tag lookup failed". Tags are now shared across containers in
the auth table, and a fault falls back to the last tags this container read.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError

from strategies import iam_strategy

ROLE = "m2-dev-AssetServiceStack-AssetsApiFnServiceRole-ABC"
TAGS = {"MediaLakeServiceCaller": "true"}


class Shared:
    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.puts = []

    def get(self, role):
        return self.rows.get(role)

    def put(self, role, tags):
        self.puts.append(role)
        self.rows[role] = tags


class Iam:
    def __init__(self, error=None):
        self.error, self.calls = error, 0

    def list_role_tags(self, RoleName):  # noqa: N803 — boto3 keyword
        self.calls += 1
        if self.error:
            raise self.error
        return {"Tags": [{"Key": k, "Value": v} for k, v in TAGS.items()]}


def _throttled():
    return ClientError(
        {"Error": {"Code": "Throttling", "Message": "Rate exceeded"}}, "ListRoleTags"
    )


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(iam_strategy, "_ROLE_TAGS", {})


def test_tags_another_container_read_need_no_iam_call(monkeypatch):
    iam = Iam(error=_throttled())
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: iam)
    monkeypatch.setattr(iam_strategy, "_shared_role_tags", lambda: Shared({ROLE: TAGS}))
    assert iam_strategy._default_role_tags(ROLE) == TAGS
    assert iam.calls == 0


def test_tags_read_from_iam_are_shared(monkeypatch):
    shared = Shared()
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam())
    monkeypatch.setattr(iam_strategy, "_shared_role_tags", lambda: shared)
    assert iam_strategy._default_role_tags(ROLE) == TAGS
    assert shared.puts == [ROLE]


def test_an_iam_fault_serves_the_last_tags_this_container_read(monkeypatch):
    monkeypatch.setattr(iam_strategy, "_shared_role_tags", lambda: None)
    import time

    # Expired 1000 s ago, within the hour a fault may serve stale tags.
    monkeypatch.setattr(iam_strategy, "_ROLE_TAGS", {ROLE: (time.monotonic() - 1300, TAGS)})
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam(error=_throttled()))
    assert iam_strategy._default_role_tags(ROLE) == TAGS


def test_an_iam_fault_with_nothing_known_names_its_cause(monkeypatch):
    monkeypatch.setattr(iam_strategy, "_shared_role_tags", lambda: None)
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam(error=_throttled()))
    with pytest.raises(ClientError, match="Throttling"):
        iam_strategy._default_role_tags(ROLE)


def test_a_shared_cache_fault_falls_back_to_iam(monkeypatch):
    class Broken:
        def get(self, role):
            raise RuntimeError("table down")

        def put(self, role, tags):
            raise RuntimeError("table down")

    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam())
    monkeypatch.setattr(iam_strategy, "_shared_role_tags", lambda: Broken())
    assert iam_strategy._default_role_tags(ROLE) == TAGS


def test_the_dependency_fault_carries_the_iam_error_code():
    from unittest.mock import MagicMock

    from shared_utilities.caller_proof import ProvenCaller

    from strategies.gateway_client_strategy import DependencyError

    s = iam_strategy.IAMStrategy.__new__(iam_strategy.IAMStrategy)
    s._service_role_prefix = "m2-dev-"
    s._pipeline_role_prefix = "m2-dev-pipe-role-"
    s._role_tags = MagicMock(side_effect=_throttled())
    caller = ProvenCaller(account="1", role_name=ROLE, arn="arn")
    with pytest.raises(DependencyError, match="Throttling"):
        s._is_platform_caller(caller, "asset-service")


def test_tags_older_than_an_hour_are_not_served_on_a_fault(monkeypatch):
    import time

    monkeypatch.setattr(iam_strategy, "_shared_role_tags", lambda: None)
    monkeypatch.setattr(iam_strategy, "_ROLE_TAGS", {ROLE: (time.monotonic() - 4000, TAGS)})
    monkeypatch.setattr(iam_strategy, "_iam_client", lambda: Iam(error=_throttled()))
    with pytest.raises(ClientError):
        iam_strategy._default_role_tags(ROLE)

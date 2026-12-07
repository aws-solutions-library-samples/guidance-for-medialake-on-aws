"""Unit tests for the agents Transaction Search custom resource handler.

The resource makes the account ready for agent runtime trace delivery: a
CloudWatch Logs resource policy that lets X-Ray write spans, then the X-Ray
trace segment destination on CloudWatch Logs. Both are account-and-Region
singletons, so the handler adopts what exists, writes only what is missing,
survives a race with another environment and never touches indexing.
"""

import importlib.util
import json
import os
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "transaction_search"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("agents_transaction_search_handler", _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

ACCOUNT = "123456789012"
REGION = "us-east-1"
SPANS_ARN = f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:aws/spans:*"
SIGNALS_ARN = f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/application-signals/data:*"
PROPS = {
    "Account": ACCOUNT,
    "Region": REGION,
    "Partition": "aws",
    "PolicyName": "TransactionSearchXRayAccess",
    "SpansLogGroup": "aws/spans",
    "ApplicationSignalsLogGroup": "/aws/application-signals/data",
    "Revision": "1",
}
PHYSICAL_ID = f"transaction-search-{ACCOUNT}-{REGION}"


def _err(code: str, op: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


def granting_document(resources=None) -> str:
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": ["xray.amazonaws.com"]},
                    "Action": "logs:PutLogEvents",
                    "Resource": resources or [SPANS_ARN, SIGNALS_ARN],
                }
            ],
        }
    )


def other_document(sid: str = "Other") -> str:
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": sid,
                    "Effect": "Allow",
                    "Principal": {"Service": "es.amazonaws.com"},
                    "Action": ["logs:PutLogEvents", "logs:CreateLogStream"],
                    "Resource": f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/es/*",
                }
            ],
        }
    )


class FakeLogs:
    def __init__(self, policies=None):
        # name -> policy dict as DescribeResourcePolicies returns it
        self.policies: dict[str, dict] = {}
        for policy in policies or []:
            self.policies[policy["policyName"]] = policy
        self.puts: list[tuple[str, dict]] = []
        self.describes = 0
        self.put_errors: list[str] = []
        #: called after a scripted put error, to simulate the other writer
        self.on_put_error = None

    def add(self, name: str, document: str, **extra) -> None:
        self.policies[name] = {"policyName": name, "policyDocument": document, **extra}

    def describe_resource_policies(self, **kwargs):
        self.describes += 1
        items = list(self.policies.values())
        start = int(kwargs.get("nextToken") or 0)
        page = items[start : start + 3]
        result = {"resourcePolicies": page}
        if start + 3 < len(items):
            result["nextToken"] = str(start + 3)
        return result

    def put_resource_policy(self, *, policyName, policyDocument):
        if self.put_errors:
            code = self.put_errors.pop(0)
            if self.on_put_error:
                self.on_put_error(self)
            raise _err(code, "PutResourcePolicy")
        account_level = [
            p
            for p in self.policies.values()
            if not p.get("resourceArn") and p.get("policyScope") in (None, "ACCOUNT")
        ]
        if policyName not in self.policies and len(account_level) >= 10:
            raise _err("LimitExceededException", "PutResourcePolicy")
        self.puts.append((policyName, json.loads(policyDocument)))
        self.add(policyName, policyDocument)
        return {}


class FakeXRay:
    """Has no update_indexing_rule: calling it fails the test."""

    def __init__(self, destination="XRay", status="ACTIVE"):
        self.destination = destination
        self.status = status
        self.gets = 0
        self.updates: list[str] = []
        self.update_errors: list[str] = []
        self.on_update_error = None
        #: statuses returned by successive gets after the first
        self.status_script: list[str] = []
        self.update_status = "ACTIVE"

    def get_trace_segment_destination(self):
        self.gets += 1
        if self.gets > 1 and self.status_script:
            self.status = self.status_script.pop(0)
        return {"Destination": self.destination, "Status": self.status}

    def update_trace_segment_destination(self, *, Destination):  # noqa: N803
        if self.update_errors:
            code = self.update_errors.pop(0)
            if self.on_update_error:
                self.on_update_error(self)
            raise _err(code, "UpdateTraceSegmentDestination")
        self.updates.append(Destination)
        self.destination = Destination
        self.status = self.update_status
        return {"Destination": Destination, "Status": self.status}


@pytest.fixture
def fakes(monkeypatch):
    logs, xray = FakeLogs(), FakeXRay()
    sleeps: list[float] = []
    monkeypatch.setattr(_mod, "logs", logs)
    monkeypatch.setattr(_mod, "xray", xray)
    monkeypatch.setattr(_mod.time, "sleep", sleeps.append)
    return logs, xray, sleeps


def _event(request_type="Create", **overrides):
    return {"RequestType": request_type, "ResourceProperties": {**PROPS, **overrides}}


def test_adopts_an_enabled_account(fakes):
    logs, xray, _ = fakes
    xray.destination = "CloudWatchLogs"
    logs.add("TransactionSearchXRayAccess", granting_document())

    result = _mod.handler(_event(), None)

    assert logs.puts == []
    assert xray.updates == []
    assert result["PhysicalResourceId"] == PHYSICAL_ID
    assert result["Data"]["PolicyOutcome"] == "adopted:TransactionSearchXRayAccess"
    assert result["Data"]["DestinationOutcome"] == "adopted"
    assert "Status" not in result["Data"]


def test_adopts_a_granting_policy_under_another_name(fakes):
    logs, xray, _ = fakes
    xray.destination = "CloudWatchLogs"
    logs.add("SomeoneElsesPolicy", granting_document(["arn:aws:logs:*:*:log-group:*"]))

    result = _mod.handler(_event(), None)

    assert logs.puts == []
    assert result["Data"]["PolicyName"] == "SomeoneElsesPolicy"


def test_creates_the_policy_and_switches_the_destination(fakes):
    logs, xray, _ = fakes

    result = _mod.handler(_event(), None)

    assert len(logs.puts) == 1
    name, doc = logs.puts[0]
    assert name == "TransactionSearchXRayAccess"
    (statement,) = doc["Statement"]
    assert statement["Effect"] == "Allow"
    assert statement["Principal"] == {"Service": "xray.amazonaws.com"}
    assert statement["Action"] == "logs:PutLogEvents"
    assert statement["Resource"] == [SPANS_ARN, SIGNALS_ARN]
    assert statement["Condition"] == {
        "ArnLike": {"aws:SourceArn": f"arn:aws:xray:{REGION}:{ACCOUNT}:*"},
        "StringEquals": {"aws:SourceAccount": ACCOUNT},
    }
    assert xray.updates == ["CloudWatchLogs"]
    assert result["Data"]["PolicyOutcome"] == "created"
    assert result["Data"]["DestinationOutcome"] == "enabled"


def test_already_enabled_destination_only_gets_the_policy(fakes):
    logs, xray, _ = fakes
    xray.destination = "CloudWatchLogs"

    result = _mod.handler(_event(), None)

    assert [n for n, _ in logs.puts] == ["TransactionSearchXRayAccess"]
    assert xray.updates == []
    assert result["Data"]["DestinationOutcome"] == "adopted"


def test_merges_into_our_policy_and_keeps_its_other_statements(fakes):
    logs, _, _ = fakes
    logs.add("TransactionSearchXRayAccess", other_document("Foreign"))

    result = _mod.handler(_event(), None)

    ((name, doc),) = logs.puts
    assert name == "TransactionSearchXRayAccess"
    sids = [s.get("Sid") for s in doc["Statement"]]
    assert sids == ["Foreign", "TransactionSearchXRayAccess"]
    assert result["Data"]["PolicyOutcome"] == "merged"


def test_the_policy_limit_fails_with_the_way_out(fakes):
    logs, xray, _ = fakes
    for i in range(10):
        logs.add(f"Policy{i}", other_document())

    with pytest.raises(RuntimeError) as exc:
        _mod.handler(_event(), None)

    message = str(exc.value)
    assert "10" in message
    assert "runtime_tracing_enabled" in message
    assert "Policy3" in message
    assert logs.puts == []
    assert xray.updates == []


def test_resource_scoped_policies_are_neither_adopted_nor_counted(fakes):
    logs, xray, _ = fakes
    xray.destination = "CloudWatchLogs"
    for i in range(9):
        logs.add(f"Policy{i}", other_document())
    logs.add(
        "GroupScoped",
        granting_document(),
        resourceArn=f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:aws/spans",
    )
    logs.add("ScopedByField", granting_document(), policyScope="RESOURCE")

    result = _mod.handler(_event(), None)

    assert result["Data"]["PolicyOutcome"] == "created"
    assert [n for n, _ in logs.puts] == ["TransactionSearchXRayAccess"]


def test_a_lost_policy_race_adopts_the_winner(fakes):
    logs, _, _ = fakes
    logs.put_errors = ["OperationAbortedException"]
    logs.on_put_error = lambda f: f.add("OtherEnvPolicy", granting_document())

    result = _mod.handler(_event(), None)

    assert logs.puts == []
    assert result["Data"]["PolicyOutcome"] == "adopted:OtherEnvPolicy"


def test_a_limit_race_adopts_the_winner(fakes):
    logs, _, _ = fakes
    logs.put_errors = ["LimitExceededException"]
    logs.on_put_error = lambda f: f.add("OtherEnvPolicy", granting_document())

    result = _mod.handler(_event(), None)

    assert result["Data"]["PolicyOutcome"] == "adopted:OtherEnvPolicy"


def test_a_lost_destination_race_adopts_the_winner(fakes):
    _, xray, _ = fakes
    xray.update_errors = ["InvalidRequestException"]

    def other_env_switched(x):
        x.destination = "CloudWatchLogs"

    xray.on_update_error = other_env_switched

    result = _mod.handler(_event(), None)

    assert xray.updates == []
    assert result["Data"]["DestinationOutcome"] == "adopted-after-race"


def test_a_throttled_update_retries(fakes):
    _, xray, sleeps = fakes
    xray.update_errors = ["ThrottledException", "ThrottledException"]

    result = _mod.handler(_event(), None)

    assert xray.updates == ["CloudWatchLogs"]
    assert sleeps == [_mod._UPDATE_RETRY_SECONDS] * 2
    assert result["Data"]["DestinationOutcome"] == "enabled"


def test_pending_is_left_for_is_complete(fakes):
    _, xray, sleeps = fakes
    xray.update_status = "PENDING"

    result = _mod.handler(_event(), None)

    assert result["Data"]["DestinationOutcome"] == "enabled"
    assert "Status" not in result["Data"]
    assert int(result["Data"]["WaitStartedAt"]) > 0
    assert sleeps == []


def _poll(data=None, request_type="Create"):
    return {
        "RequestType": request_type,
        "PhysicalResourceId": PHYSICAL_ID,
        "ResourceProperties": PROPS,
        "Data": data if data is not None else {"WaitStartedAt": "1000"},
    }


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(_mod.time, "time", lambda: now["t"])
    return now


def test_is_complete_on_an_already_active_destination(fakes, clock):
    _, xray, _ = fakes
    xray.destination = "CloudWatchLogs"

    assert _mod.is_complete(_poll(), None) == {"IsComplete": True, "Data": {"Status": "ACTIVE"}}
    assert xray.gets == 1


def test_is_complete_waits_through_pending_then_completes(fakes, clock):
    _, xray, _ = fakes
    xray.destination, xray.status = "CloudWatchLogs", "PENDING"
    xray.status_script = ["PENDING", "ACTIVE"]

    clock["t"] = 1000 + 60
    assert _mod.is_complete(_poll(), None) == {"IsComplete": False}
    clock["t"] = 1000 + 600
    assert _mod.is_complete(_poll(), None) == {"IsComplete": False}
    clock["t"] = 1000 + 900
    assert _mod.is_complete(_poll(), None) == {"IsComplete": True, "Data": {"Status": "ACTIVE"}}


def test_is_complete_fails_when_still_pending_past_the_limit(fakes, clock, monkeypatch):
    _, xray, _ = fakes
    xray.destination, xray.status = "CloudWatchLogs", "PENDING"
    monkeypatch.setenv("ACTIVE_WAIT_SECONDS", "1500")

    clock["t"] = 1000 + 1499
    assert _mod.is_complete(_poll(), None) == {"IsComplete": False}
    clock["t"] = 1000 + 1500
    with pytest.raises(RuntimeError) as exc:
        _mod.is_complete(_poll(), None)

    message = str(exc.value)
    assert "still PENDING after 25 minutes" in message
    assert "Re-run the deploy" in message


def test_is_complete_fails_when_the_destination_was_switched_back(fakes, clock):
    _, xray, _ = fakes
    xray.destination = "XRay"

    with pytest.raises(RuntimeError, match="switched it back"):
        _mod.is_complete(_poll(), None)


def test_is_complete_fails_on_an_unexpected_status(fakes, clock):
    _, xray, _ = fakes
    xray.destination, xray.status = "CloudWatchLogs", "FAILED"

    with pytest.raises(RuntimeError, match="'FAILED'"):
        _mod.is_complete(_poll(), None)


def test_is_complete_on_delete_makes_no_call(fakes):
    _, xray, _ = fakes

    assert _mod.is_complete(_poll(request_type="Delete"), None) == {"IsComplete": True}
    assert xray.gets == 0


def test_delete_changes_nothing(fakes):
    logs, xray, _ = fakes

    result = _mod.handler(_event("Delete"), None)

    assert result == {"PhysicalResourceId": PHYSICAL_ID}
    assert logs.describes == 0
    assert logs.puts == []
    assert xray.gets == 0
    assert xray.updates == []


def test_update_behaves_like_create(fakes):
    logs, xray, _ = fakes

    result = _mod.handler(_event("Update"), None)

    assert result["PhysicalResourceId"] == PHYSICAL_ID
    assert len(logs.puts) == 1
    assert xray.updates == ["CloudWatchLogs"]


def test_a_missing_property_is_rejected(fakes):
    with pytest.raises(ValueError, match="Account"):
        _mod.handler(_event(Account=""), None)


def test_access_denied_raises(fakes, monkeypatch):
    logs, xray, _ = fakes
    xray.destination = "CloudWatchLogs"
    logs.add("TransactionSearchXRayAccess", granting_document())

    def denied():
        raise _err("AccessDeniedException", "GetTraceSegmentDestination")

    monkeypatch.setattr(xray, "get_trace_segment_destination", denied)

    with pytest.raises(ClientError):
        _mod.handler(_event(), None)

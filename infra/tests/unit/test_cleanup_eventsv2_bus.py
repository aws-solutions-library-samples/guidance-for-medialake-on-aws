"""The cleanup sweep deletes the EventBridge V2 bus a force-deleted DataPlaneStack leaves.

``AWS::EventsV2::EventBus`` is listed only by the ``eventbridgev2`` API, so the classic
``cleanup_eventbridge`` never sees it. A destroy that force-deleted ``DataPlaneStack``
orphaned ``<prefix>-<env>-events`` and the next deploy failed with "Resource already
exists" (seen on a destroy of a dev environment, 2026-12-20).

The first fix called the ``eventbridgev2`` client, which the Lambda runtime's boto3 does not
have (the service is first in boto3 1.43.102): the sweep reported "Unknown service" and left
the bus behind again (dev environment destroy, 2026-12-21). It now goes through the Cloud
Control API, which every boto3 has and which manages the four ``AWS::EventsV2::*`` types.

These tests execute ``cleanup_eventbridge_v2`` from cicd/medialake-cleanup.yaml against a
stub Cloud Control client.
"""

from __future__ import annotations

import fnmatch
import json
import sys
import types
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"

BUS = "AWS::EventsV2::EventBus"
SUBSCRIBER = "AWS::EventsV2::Subscriber"
SOURCE = "AWS::EventsV2::EventSource"
ACCOUNT = "111111111111"
ARN = f"arn:aws:events:us-east-1:{ACCOUNT}:" + "{path}"


def bus_arn(name):
    return ARN.format(path=f"event-busv2/{name}/abc")


def sub_arn(name):
    return ARN.format(path=f"subscriber/{name}/def")


def src_arn(name):
    return ARN.format(path=f"event-sourcev2/aws.service/{name}/ghi")


class _Loader(yaml.SafeLoader):
    pass


def _intrinsic(loader, suffix, node):
    """Keep a scalar intrinsic's text (``!Sub`` strings), so resource scopes can be read."""
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    return None


_Loader.add_multi_constructor("!", _intrinsic)


class _NotFound(Exception):
    pass


class _CloudControl:
    """Stub of the ``cloudcontrol`` client.

    ``resources`` maps a type name to ``{identifier: properties}``. ``calls`` records every
    delete in order as ``(type, identifier)``. A delete is asynchronous, as in the service:
    it answers ``IN_PROGRESS`` and the status call answers the outcome.
    """

    def __init__(self, resources, *, missing=(), failing=None, unreadable=()):
        self.resources = {kind: dict(items) for kind, items in resources.items()}
        self.missing = set(missing)
        self.failing = dict(failing or {})  # identifier -> (ErrorCode, StatusMessage)
        self.unreadable = set(unreadable)
        self.calls: list[tuple[str, str]] = []
        self._tokens: dict[str, str] = {}

    def get_paginator(self, name):
        assert name == "list_resources", name
        outer = self

        class _P:
            def paginate(self, *, TypeName):  # noqa: N803
                ids = list(outer.resources.get(TypeName, {}))
                yield {"ResourceDescriptions": [{"Identifier": i} for i in ids[:1]]}
                yield {"ResourceDescriptions": [{"Identifier": i} for i in ids[1:]]}

        return _P()

    def get_resource(self, *, TypeName, Identifier):  # noqa: N803
        if Identifier in self.unreadable:
            raise RuntimeError("AccessDeniedException: events:DescribeSubscriber")
        props = self.resources[TypeName][Identifier]
        return {"ResourceDescription": {"Identifier": Identifier, "Properties": json.dumps(props)}}

    def delete_resource(self, *, TypeName, Identifier):  # noqa: N803
        if Identifier in self.missing:
            raise _NotFound("ResourceNotFoundException: gone")
        self.calls.append((TypeName, Identifier))
        token = f"token-{len(self.calls)}"
        self._tokens[token] = Identifier
        return {"ProgressEvent": {"OperationStatus": "IN_PROGRESS", "RequestToken": token}}

    def get_resource_request_status(self, *, RequestToken):  # noqa: N803
        identifier = self._tokens[RequestToken]
        if identifier in self.failing:
            code, message = self.failing[identifier]
            event = {"OperationStatus": "FAILED", "ErrorCode": code, "StatusMessage": message}
        else:
            event = {"OperationStatus": "SUCCESS"}
        return {"ProgressEvent": {**event, "RequestToken": RequestToken}}


def _estate(buses, *, subscribers=None, sources=None, **kwargs):
    """A stub holding ``buses`` (names), with ``{bus name: [names]}`` of dependants on each."""
    resources = {
        BUS: {bus_arn(n): {"EventBusArn": bus_arn(n)} for n in buses},
        SUBSCRIBER: {},
        SOURCE: {},
    }
    for bus, names in (subscribers or {}).items():
        for n in names:
            resources[SUBSCRIBER][sub_arn(n)] = {
                "SubscriberArn": sub_arn(n),
                "EventBusArn": bus_arn(bus),
            }
    for bus, names in (sources or {}).items():
        for n in names:
            resources[SOURCE][src_arn(n)] = {
                "EventSourceArn": src_arn(n),
                "EventBusArn": bus_arn(bus),
            }
    return _CloudControl(resources, **kwargs)


def _namespace(client, services=None) -> dict:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = doc["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: client
    fake.session = types.SimpleNamespace(
        Session=lambda: types.SimpleNamespace(region_name="us-east-1")
    )
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    ns: dict = {}
    try:
        exec(compile(code, "cleanup", "exec"), ns)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)

    def _make_client(service):
        if services is not None:
            services.append(service)
        return client

    ns["make_client"] = _make_client
    # A delete is polled every few seconds; the stub answers at once.
    ns["time"] = types.SimpleNamespace(time=lambda: 0.0, sleep=lambda seconds: None)
    return ns


def _run(client, prefix="ml2"):
    services: list[str] = []
    cleaned, errors = _namespace(client, services)["cleanup_eventbridge_v2"](prefix)
    return cleaned, errors, services


def test_a_prefixed_bus_is_deleted():
    client = _estate(["ml2-dev-events"])
    cleaned, errors, _ = _run(client)
    assert client.calls == [(BUS, bus_arn("ml2-dev-events"))]
    assert not errors
    assert cleaned == ["events-v2-bus:ml2-dev-events"]


def test_it_never_asks_for_the_eventbridgev2_client():
    """The Lambda runtime's boto3 does not know that service, which is the defect."""
    client = _estate(["ml2-dev-events"], subscribers={"ml2-dev-events": ["ml2-dev-a"]})
    _, _, services = _run(client)
    assert set(services) == {"cloudcontrol"}
    code = _template()["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"][
        "ZipFile"
    ]
    assert "make_client('eventbridgev2')" not in code


def test_a_bus_without_the_prefix_is_never_touched():
    client = _estate(["other-dev-events", "ml20-dev-events", "ml2-dev-events"])
    _run(client)
    assert client.calls == [(BUS, bus_arn("ml2-dev-events"))]


def test_a_bus_with_dependants_is_emptied_before_it_is_deleted():
    client = _estate(
        ["ml2-dev-events"],
        subscribers={"ml2-dev-events": ["ml2-dev-connector-a", "ml2-dev-trigger-b"]},
        sources={"ml2-dev-events": ["ml2-dev-s3", "ml2-dev-states"]},
    )
    cleaned, errors, _ = _run(client)
    assert not errors
    assert [t for t, _ in client.calls] == [SUBSCRIBER, SUBSCRIBER, SOURCE, SOURCE, BUS]
    assert {i for t, i in client.calls if t == SUBSCRIBER} == {
        sub_arn("ml2-dev-connector-a"),
        sub_arn("ml2-dev-trigger-b"),
    }
    assert {i for t, i in client.calls if t == SOURCE} == {
        src_arn("ml2-dev-s3"),
        src_arn("ml2-dev-states"),
    }
    assert len(cleaned) == 5
    assert "events-v2-event-source:ml2-dev-s3@ml2-dev-events" in cleaned
    assert "events-v2-subscriber:ml2-dev-trigger-b@ml2-dev-events" in cleaned


def test_only_dependants_on_a_prefixed_bus_are_removed():
    """The list names an ARN and nothing else, so the bus is read from each candidate."""
    client = _estate(
        ["ml2-dev-events", "other-events"],
        subscribers={
            "ml2-dev-events": ["ml2-dev-a"],
            "other-events": ["ml2-dev-lookalike", "other-b"],
        },
        sources={"other-events": ["other-s3"]},
    )
    _run(client)
    deleted = {i for _, i in client.calls}
    assert sub_arn("ml2-dev-a") in deleted and bus_arn("ml2-dev-events") in deleted
    assert sub_arn("ml2-dev-lookalike") not in deleted, "named like ours, but on another bus"
    assert sub_arn("other-b") not in deleted and src_arn("other-s3") not in deleted
    assert bus_arn("other-events") not in deleted


def test_a_failed_dependant_delete_keeps_the_bus_and_reports():
    client = _estate(
        ["ml2-dev-events"],
        subscribers={"ml2-dev-events": ["ml2-dev-connector-a"]},
        failing={sub_arn("ml2-dev-connector-a"): ("AccessDenied", "not allowed")},
    )
    cleaned, errors, _ = _run(client)
    assert (BUS, bus_arn("ml2-dev-events")) not in client.calls
    assert errors and "AccessDenied" in errors[0]
    assert not cleaned


def test_a_dependant_that_cannot_be_read_keeps_the_bus_and_reports():
    client = _estate(
        ["ml2-dev-events"],
        subscribers={"ml2-dev-events": ["ml2-dev-connector-a"]},
        unreadable={sub_arn("ml2-dev-connector-a")},
    )
    cleaned, errors, _ = _run(client)
    assert client.calls == []
    assert errors and "AccessDenied" in errors[0]
    assert not cleaned


def test_an_already_deleted_bus_counts_as_cleaned():
    bus = bus_arn("ml2-dev-events")
    client = _estate(["ml2-dev-events"], missing={bus})
    cleaned, errors, _ = _run(client)
    assert not errors
    assert cleaned == ["events-v2-bus:ml2-dev-events (already deleted)"]


def test_a_delete_that_finishes_as_not_found_counts_as_cleaned():
    bus = bus_arn("ml2-dev-events")
    client = _estate(["ml2-dev-events"], failing={bus: ("NotFound", "Resource not found")})
    cleaned, errors, _ = _run(client)
    assert not errors
    assert cleaned == ["events-v2-bus:ml2-dev-events (already deleted)"]


def test_a_failed_bus_delete_is_reported():
    bus = bus_arn("ml2-dev-events")
    client = _estate(["ml2-dev-events"], failing={bus: ("GeneralServiceException", "still in use")})
    cleaned, errors, _ = _run(client)
    assert not cleaned
    assert errors and "still in use" in errors[0]


def test_a_region_without_the_client_reports_an_error():
    def _no_client(service):
        raise RuntimeError("Unknown service: 'cloudcontrol'")

    ns = _namespace(_estate([]))
    ns["make_client"] = _no_client
    cleaned, errors = ns["cleanup_eventbridge_v2"]("ml2")
    assert not cleaned
    assert errors and "cloudcontrol" in errors[0]


def test_a_deployment_with_no_bus_does_nothing_more():
    client = _estate(["other-events"], subscribers={"other-events": ["ml2-dev-lookalike"]})
    cleaned, errors, _ = _run(client)
    assert client.calls == [] and not cleaned and not errors


def _template() -> dict:
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)


def test_the_sweep_runs_the_task_after_the_classic_bus():
    code = _template()["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"][
        "ZipFile"
    ]
    classic = code.index("('EventBridge', cleanup_eventbridge)")
    assert code.index("('EventBridge V2', cleanup_eventbridge_v2)") > classic


def _as_list(value) -> list:
    return [value] if isinstance(value, str) else list(value or [])


def _statements() -> list[dict]:
    role = _template()["Resources"]["CleanupLambdaRole"]
    return [s for p in role["Properties"]["Policies"] for s in p["PolicyDocument"]["Statement"]]


def test_the_role_has_the_v2_rights_with_a_typed_resource_scope():
    scoped = [s for s in _statements() if s.get("Sid") == "EventsV2BusCleanup"]
    assert len(scoped) == 1
    # The delete handlers describe what they delete, so those rights ride along.
    assert set(scoped[0]["Action"]) == {
        "events:DeleteSubscriber",
        "events:DescribeSubscriber",
        "events:DeleteEventSource",
        "events:DescribeEventSource",
    }
    resources = scoped[0]["Resource"]
    assert len(resources) == 3
    assert all(isinstance(r, str) and r != "*" for r in resources)
    # Every resource names an EventsV2 type in this account and Region; none is a
    # bare wildcard.
    for kind in ("event-busv2/", "subscriber/", "event-sourcev2/"):
        assert any(f":events:${{AWS::Region}}:${{AWS::AccountId}}:{kind}" in r for r in resources)
    # List calls name no resource (probed for ListSubscribers), so they sit apart.
    listing = [s for s in _statements() if s.get("Sid") == "EventsV2Listing"]
    assert len(listing) == 1
    assert set(listing[0]["Action"]) == {"events:ListSubscribers", "events:ListEventSources"}
    assert listing[0]["Resource"] == "*"


def test_the_role_scope_matches_the_arns_the_service_really_issues():
    """An event source's ARN is ``event-sourcev2/<provider>/<name>/<id>``. The scope once named
    ``event-source/*``, which matches none of them, so every source delete would be denied."""
    scoped = next(s for s in _statements() if s.get("Sid") == "EventsV2BusCleanup")
    patterns = [
        r.replace("${AWS::Partition}", "aws")
        .replace("${AWS::Region}", "us-east-1")
        .replace("${AWS::AccountId}", ACCOUNT)
        for r in scoped["Resource"]
    ]
    for arn in (bus_arn("ml2-dev-events"), sub_arn("ml2-dev-a"), src_arn("ml2-dev-s3")):
        assert any(fnmatch.fnmatchcase(arn, pattern) for pattern in patterns), arn


def test_the_role_may_call_cloud_control_for_the_v2_types():
    """Cloud Control calls are authorised under the ``cloudformation:`` IAM prefix, not
    ``cloudcontrol:`` (the CLI and SDK service name). The first version of this grant used the
    wrong prefix and the live sweep was denied on ``cloudformation:ListResources``."""
    granted = [s for s in _statements() if s.get("Sid") == "CloudControlEventsV2"]
    assert len(granted) == 1
    assert set(granted[0]["Action"]) == {
        "cloudformation:ListResources",
        "cloudformation:GetResource",
        "cloudformation:DeleteResource",
        "cloudformation:GetResourceRequestStatus",
    }
    assert not any(
        a.startswith("cloudcontrol:") for s in _statements() for a in _as_list(s.get("Action"))
    )
    resource = granted[0]["Resource"]
    assert ":cloudformation:${AWS::Region}:${AWS::AccountId}:resource/*" in resource
    # No type scope exists. The code names only EventsV2 types.
    code = _template()["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"][
        "ZipFile"
    ]
    start = code.index("def cleanup_eventbridge_v2")
    body = code[start : code.index("\n\n\n# =====", start)]
    assert "AWS::EventsV2::" in body
    named = {part.split("'")[0] for part in body.split("'AWS::")[1:]}
    assert all(name.startswith("EventsV2::") for name in named), named


def test_the_bus_delete_right_is_still_granted_by_the_classic_statement():
    actions = {a for s in _statements() for a in _as_list(s.get("Action"))}
    assert {"events:DeleteEventBus", "events:DescribeEventBus", "events:ListEventBuses"} <= actions

"""Read a stack's app-bus consumers whether they are classic rules or EventsV2 subscribers.

Stack tests assert facts like "this stack routes ``AssetCreated`` to this queue".
Since ``constructs.data.app_bus.app_bus_rule``, such a consumer is an
``AWS::Events::Rule`` in a Region without EventsV2 and an
``AWS::EventsV2::Subscriber`` in one with it. :func:`consumer_template` returns a
``Template`` in which every subscriber also appears as the classic rule it
replaced (``EventPattern``, ``EventBusName``, ``Targets[0].Arn``), so the same
assertion holds for both forms. Anything specific to V2 (retry, DLQ kind, batch
size) is pinned once in ``tests/constructs/data/test_app_bus.py``.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from aws_cdk.assertions import Template

#: Appended to a subscriber's logical id for its classic view.
VIEW_SUFFIX = "ClassicView"


def _rule_view(subscriber: dict[str, Any], parameters: dict[str, Any]) -> dict[str, Any]:
    props = subscriber["Properties"]
    (flt,) = props["FilterConfiguration"]["Filters"]
    invoke = props["InvokeConfiguration"]
    target: dict[str, Any] = {"Arn": invoke["TargetArn"], "Id": "Target0"}
    sqs = invoke.get("SqsParameters")
    if sqs and "MessageGroupId" in sqs:
        target["SqsParameters"] = {"MessageGroupId": sqs["MessageGroupId"]}
    # The facts a classic target's tests pin, in their V2 form: a retry policy, and a
    # dead-letter queue (on V2 it holds failure records, tagged delivery-failure).
    retry = props.get("RetryPolicy") or {}
    if retry:
        target["RetryPolicy"] = {
            "MaximumRetryAttempts": retry.get("MaxRetryAttempts"),
            "MaximumEventAgeInSeconds": retry.get("MaxEventAgeInSeconds"),
        }
    on_failure = (props.get("OnFailureConfiguration") or {}).get("Arn")
    if on_failure is not None:
        target["DeadLetterConfig"] = {"Arn": on_failure}
    view: dict[str, Any] = {
        "EventBusName": _bus_name(props.get("EventBusArn"), parameters),
        "EventPattern": filter_pattern(flt["Pattern"]),
        "Name": props["Name"],
        "State": "DISABLED" if props.get("State") == "STOPPED" else "ENABLED",
        "Targets": [target],
    }
    if props.get("Description"):
        view["Description"] = props["Description"]
    return {"Type": "AWS::Events::Rule", "Properties": view}


def filter_pattern(pattern: Any) -> Any:
    """A V2 filter ``Pattern`` as the JSON object it stands for.

    A pattern with no resource reference is a plain JSON string. One that holds a
    reference is ``{"Fn::Join": ["", [text, intrinsic, text, ...]]}``; each
    intrinsic sits inside a JSON string literal, so it is put back in that string's
    place as the intrinsic object, which is how a classic ``EventPattern`` renders
    it.
    """
    if isinstance(pattern, str):
        return json.loads(pattern)
    parts = pattern["Fn::Join"][1]
    tokens: dict[str, Any] = {}
    text = ""
    for i, part in enumerate(parts):
        if isinstance(part, str):
            text += part
        else:
            marker = f"__intrinsic_{i}__"
            tokens[marker] = part
            text += marker

    def restore(node: Any) -> Any:
        if isinstance(node, str):
            return tokens.get(node, node)
        if isinstance(node, list):
            return [restore(n) for n in node]
        if isinstance(node, dict):
            return {k: restore(v) for k, v in node.items()}
        return node

    return restore(json.loads(text))


def _bus_name(arn: Any, parameters: dict[str, Any]) -> Any:
    """The classic app bus name a V2 bus ARN stands for (``{prefix}-{env}-events``).

    The ARN is usually ``{"Ref": <SSM parameter>}`` whose default names
    ``/{prefix}/{env}/events/v2-bus-arn``; inside DataPlaneStack it is the bus's own
    attribute. Anything else is returned unchanged.
    """
    if isinstance(arn, str) and ":event-busv2/" in arn:
        return arn.split(":event-busv2/", 1)[1].split("/", 1)[0]
    if isinstance(arn, dict) and "Ref" in arn:
        path = str((parameters.get(arn["Ref"]) or {}).get("Default", ""))
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[2:] == ["events", "v2-bus-arn"]:
            return f"{parts[0]}-{parts[1]}-events"
    return arn


def consumer_template(
    template: Template | dict[str, Any], *, bus_name: str | None = None
) -> Template:
    """``template`` plus a classic-rule view of each EventsV2 subscriber in it."""
    raw = template.to_json() if isinstance(template, Template) else template
    out = copy.deepcopy(raw)
    resources = out.setdefault("Resources", {})
    for lid, resource in list(resources.items()):
        if resource.get("Type") != "AWS::EventsV2::Subscriber":
            continue
        view = _rule_view(resource, out.get("Parameters", {}))
        if bus_name is not None:
            view["Properties"]["EventBusName"] = bus_name
        resources[f"{lid}{VIEW_SUFFIX}"] = view
    return Template.from_json(out)


def consumer_rules(template: Template | dict[str, Any], **kw: Any) -> dict[str, dict[str, Any]]:
    """``{logical_id: resource}`` for every classic rule or subscriber view."""
    return consumer_template(template, **kw).find_resources("AWS::Events::Rule")

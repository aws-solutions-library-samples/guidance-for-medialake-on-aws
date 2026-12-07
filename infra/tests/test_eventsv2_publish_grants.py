"""Every app-event publisher can publish to EventsV2, and every one is told to.

Two ways a producer can silently stay on the classic bus once the platform runs on
EventsV2:

1. **No V2 grant.** Its role may ``events:PutEvents`` on the classic app bus but not
   on the V2 bus. The publisher then gets ``AccessDenied`` from EventsV2.
   ``EventsV2PublishGrantMirror`` adds the V2 grant for every classic one; this test
   checks the synthesized policies, so a grant the mirror cannot see (an inline role
   policy, a raw ``CfnPolicy``) fails here instead of in production.
2. **No ``EVENT_BUS_ARN``.** A function with only ``EVENT_BUS_NAME`` keeps the
   classic transport. Its events still reach classic rules through the bridge, but
   never a V2 subscriber — a consumer migrated to V2 would miss them with no error
   anywhere. ``LambdaFactory`` injects the variable; functions built outside it must
   use ``constructs.data.eventsv2.event_bus_env``.

Works off the real synthesized app (the default deploy-config Region offers
EventsV2), for the same reason as ``test_ssm_deploy_order``: the grants are added by
an aspect and by many stacks, and only the output shows the result.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests._consumer_routes import filter_pattern
from tests.test_ssm_deploy_order import _synthesize_app

_V2_RESOURCE = ":event-busv2/"


@pytest.fixture(scope="module")
def templates(tmp_path_factory) -> dict[str, dict[str, Any]]:
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("eventsv2_grants"))
    out = {}
    for name, artifact in manifest["artifacts"].items():
        if artifact["type"] != "aws:cloudformation:stack":
            continue
        template_file = artifact["properties"]["templateFile"]
        out[name] = json.loads((Path(outdir) / template_file).read_text())
    return out


def _app_bus_names(templates: dict[str, dict[str, Any]]) -> set[str]:
    return {
        r["Properties"]["Name"]
        for t in templates.values()
        for r in t.get("Resources", {}).values()
        if r["Type"] == "AWS::EventsV2::EventBus"
    }


def _documents(resource: dict[str, Any]) -> list[dict[str, Any]]:
    props = resource.get("Properties", {})
    if "PolicyDocument" in props:
        return [props["PolicyDocument"]]
    return [p["PolicyDocument"] for p in props.get("Policies", [])]


def _actions(statement: dict[str, Any]) -> list[str]:
    raw = statement.get("Action", [])
    return [raw] if isinstance(raw, str) else raw


def test_the_app_has_an_eventsv2_bus(templates):
    """Guards the test itself: with no V2 bus every assertion below is vacuous."""
    assert _app_bus_names(templates), "no AWS::EventsV2::EventBus in the synthesized app"


def test_every_classic_publish_grant_also_covers_v2(templates):
    buses = _app_bus_names(templates)
    missing = []
    for stack, template in templates.items():
        # The classic app bus inside its own stack: a grant there names it by
        # ``Fn::GetAtt <logical id>.Arn``, never by its ARN string.
        bus_ids = {
            lid
            for lid, r in template.get("Resources", {}).items()
            if r["Type"] == "AWS::Events::EventBus" and r["Properties"].get("Name") in buses
        }
        for logical_id, resource in template.get("Resources", {}).items():
            if resource["Type"] not in {
                "AWS::IAM::Policy",
                "AWS::IAM::ManagedPolicy",
                "AWS::IAM::Role",
            }:
                continue
            for doc in _documents(resource):
                rendered = json.dumps(doc)
                for statement in doc.get("Statement", []):
                    if statement.get("Effect") != "Allow":
                        continue
                    if not {"events:PutEvents", "events:*"} & set(_actions(statement)):
                        continue
                    resources = json.dumps(statement.get("Resource"))
                    for bus in buses:
                        if (
                            f":event-bus/{bus}" in resources
                            and f"{_V2_RESOURCE}{bus}/" not in rendered
                        ):
                            missing.append(f"{stack}/{logical_id}")
                    for lid in bus_ids:
                        if (
                            json.dumps({"Fn::GetAtt": [lid, "Arn"]}) in resources
                            and _V2_RESOURCE not in rendered
                        ):
                            missing.append(f"{stack}/{logical_id}")
    assert not missing, (
        "IAM policies allow PutEvents on the classic app bus but not on the EventsV2 bus: "
        + ", ".join(sorted(set(missing)))
        + ". EventsV2PublishGrantMirror only sees iam.Policy / iam.ManagedPolicy; grant "
        "through one of those, or add the V2 resource (EventsV2.bus_arn_pattern) by hand."
    )


def test_every_function_given_the_bus_name_is_given_the_v2_arn(templates):
    missing = []
    for stack, template in templates.items():
        for logical_id, resource in template.get("Resources", {}).items():
            if resource["Type"] != "AWS::Lambda::Function":
                continue
            env = resource["Properties"].get("Environment", {}).get("Variables", {})
            if "EVENT_BUS_NAME" in env and "EVENT_BUS_ARN" not in env:
                missing.append(f"{stack}/{logical_id}")
    assert not missing, (
        "Functions with EVENT_BUS_NAME but no EVENT_BUS_ARN would keep publishing to the "
        "classic bus: " + ", ".join(sorted(missing)) + ". Build them with LambdaFactory or "
        "set their bus env with constructs.data.eventsv2.event_bus_env."
    )


def _pipelines(templates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    (name,) = [n for n in templates if n.endswith("-PipelinesServiceStack")]
    return templates[name]["Resources"]


def test_deploy_worker_is_wired_for_runtime_trigger_routes(templates):
    """The deploy worker creates subscribers/schedules; without these it stays classic."""
    resources = _pipelines(templates)
    (worker,) = [
        r
        for k, r in resources.items()
        if r["Type"] == "AWS::Lambda::Function" and "DeployPipelineWorker" in k
    ]
    env = worker["Properties"]["Environment"]["Variables"]
    for key in (
        "EVENT_BUS_ARN",
        "PIPELINE_TRIGGER_DELIVERY_ROLE_ARN",
        "PIPELINE_TRIGGER_ROUTE_DLQ_ARN",
        "PIPELINE_SCHEDULE_GROUP",
    ):
        assert key in env, key
    assert any(r["Type"] == "AWS::Scheduler::ScheduleGroup" for r in resources.values())


def test_trigger_delivery_role_reaches_only_pipeline_queues(templates):
    """Least privilege: SendMessage on the pipe-* trigger queues and the route DLQ, nothing else."""
    resources = _pipelines(templates)
    role_ids = [
        k for k, r in resources.items() if r["Type"] == "AWS::IAM::Role" and "TriggerDelivery" in k
    ]
    assert role_ids
    policies = [
        r
        for r in resources.values()
        if r["Type"] == "AWS::IAM::Policy"
        and any(ref.get("Ref") in role_ids for ref in r["Properties"].get("Roles", []))
    ]
    statements = [s for p in policies for s in p["Properties"]["PolicyDocument"]["Statement"]]
    actions = {
        a
        for s in statements
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    }
    assert actions <= {"sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"}, actions
    rendered = json.dumps(statements)
    assert "-pipe-*" in rendered and '"Resource": "*"' not in rendered


def test_deploy_worker_can_pass_only_the_delivery_role_for_routes(templates):
    resources = _pipelines(templates)
    statements = [
        s
        for r in resources.values()
        # A large default policy overflows into managed policies; search both.
        if r["Type"] in {"AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"}
        for s in r["Properties"]["PolicyDocument"]["Statement"]
        if s.get("Sid") == "PassTriggerDeliveryRole"
    ]
    assert statements, "no PassTriggerDeliveryRole statement"
    (stmt,) = statements
    assert "Fn::GetAtt" in json.dumps(stmt["Resource"])  # the one role, not a wildcard
    passed = stmt["Condition"]["StringEquals"]["iam:PassedToService"]
    assert set(passed) == {"scheduler.amazonaws.com", "events.amazonaws.com"}


def _v2_subscribers(templates: dict[str, dict[str, Any]]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (stack, lid, r["Properties"])
        for stack, t in templates.items()
        for lid, r in t.get("Resources", {}).items()
        if r["Type"] == "AWS::EventsV2::Subscriber"
    ]


def _admitted_by_event_sources(pattern: dict[str, Any]) -> bool:
    from constants import EventsV2

    sources, types = pattern.get("source") or [], pattern.get("detail-type") or []
    if not sources or not types or any(not isinstance(v, str) for v in (*sources, *types)):
        return False
    admitted = {t for src in sources for t in EventsV2.AWS_EVENT_SOURCES.get(src, ())}
    return all(src in EventsV2.AWS_EVENT_SOURCES for src in sources) and set(types) <= admitted


def test_the_bus_ingests_every_aws_service_event_a_subscriber_waits_for(templates):
    """An aws.* subscriber receives only what an event source admits onto the bus."""
    from constants import EventsV2

    sources = {
        r["Properties"]["Configuration"]["AwsServiceEventsConfiguration"]["AwsService"]: json.loads(
            r["Properties"]["Configuration"]["AwsServiceEventsConfiguration"]["Pattern"]
        )["detail-type"]
        for t in templates.values()
        for r in t.get("Resources", {}).values()
        if r["Type"] == "AWS::EventsV2::EventSource"
    }
    assert sources == {k: list(v) for k, v in EventsV2.AWS_EVENT_SOURCES.items()}


def test_the_bridge_does_not_forward_aws_service_events(templates):
    """Satellite aws.* events reach the classic bus directly; bridging the primary's
    would hand those classic consumers duplicates of what V2 subscribers get."""
    from constants import EventsV2

    (bridge,) = [
        r["Properties"]
        for t in templates.values()
        for lid, r in t.get("Resources", {}).items()
        if r["Type"] == "AWS::EventsV2::Subscriber" and "ClassicBridge" in lid
    ]
    (flt,) = bridge["FilterConfiguration"]["Filters"]
    assert flt["Pattern"] == EventsV2.BRIDGE_FILTER


def test_no_v2_subscriber_waits_for_a_classic_only_event(templates):
    """No subscriber may match an event that only reaches the classic bus.

    The bridge forwards V2 to classic only, so such a subscriber silently receives
    nothing. ``constants._event_routing.CLASSIC_PRODUCERS`` is the list, shared with
    the runtime pipeline trigger routes.
    """
    from constants._event_routing import classic_reasons

    offenders = []
    for stack, lid, props in _v2_subscribers(templates):
        if ":event-bus/" in json.dumps(props["InvokeConfiguration"]["TargetArn"]):
            continue  # the V2 -> classic bridge feeds the classic bus, not a consumer
        for flt in (props.get("FilterConfiguration") or {}).get("Filters", []):
            pattern = flt.get("Pattern")
            if not isinstance(pattern, str):
                continue  # token-built; the construct resolved it before deciding
            parsed = json.loads(pattern)
            if _admitted_by_event_sources(parsed):
                continue  # AWS service events that the bus's event sources ingest
            reasons = classic_reasons(parsed)
            if reasons:
                offenders.append(f"{stack}/{lid}: {reasons}")
    assert not offenders, offenders


def _may_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether one event could match both patterns (conservative on operators)."""

    def values(pattern: dict[str, Any], key: str) -> set[str] | None:
        raw = pattern.get(key)
        if raw is None:
            return None
        if any(not isinstance(v, str) for v in raw):
            return None  # an operator: assume it may match anything
        return set(raw)

    for key in ("source", "detail-type"):
        x, y = values(a, key), values(b, key)
        if x is not None and y is not None and not x & y:
            return False
    return True


def test_no_event_reaches_one_target_from_both_buses(templates):
    """The bridge forwards every V2 event to the classic bus. A target fed by a V2
    subscriber AND a classic app-bus rule therefore gets an event twice if both
    patterns match it. Sharing a target is fine when the patterns are disjoint
    (one for classic-produced events, one for V2 ones); overlapping is not."""
    offenders = []
    for stack, t in templates.items():
        resources = t.get("Resources", {})
        v2: dict[str, list[dict[str, Any]]] = {}
        for r in resources.values():
            if r["Type"] != "AWS::EventsV2::Subscriber":
                continue
            key = json.dumps(r["Properties"]["InvokeConfiguration"]["TargetArn"], sort_keys=True)
            for flt in r["Properties"].get("FilterConfiguration", {}).get("Filters", []):
                if isinstance(flt.get("Pattern"), str):
                    v2.setdefault(key, []).append(filter_pattern(flt["Pattern"]))
        for lid, r in resources.items():
            props = r["Properties"] if r["Type"] == "AWS::Events::Rule" else None
            if not props or "EventBusName" not in props or "EventPattern" not in props:
                continue  # default-bus rules carry AWS service events, never bridged
            sources = props["EventPattern"].get("source") or []
            if sources and all(isinstance(x, str) and x.startswith("aws.") for x in sources):
                continue  # aws.* is never bridged (EventsV2.BRIDGE_FILTER)
            for target in props.get("Targets", []):
                for pattern in v2.get(json.dumps(target["Arn"], sort_keys=True), []):
                    if _may_overlap(props["EventPattern"], pattern):
                        offenders.append(f"{stack}/{lid}")
    assert not offenders, offenders


def test_every_fifo_subscriber_targets_a_fifo_queue_with_a_per_event_dedup_id(templates):
    """A constant MessageDeduplicationId makes SQS discard every message after the first."""
    from constants import EventsV2

    for stack, lid, props in _v2_subscribers(templates):
        if props["Type"] != EventsV2.FIFO:
            continue
        params = props["InvokeConfiguration"].get("SqsParameters") or {}
        assert params.get("MessageDeduplicationId") == EventsV2.SQS_DEDUP_FROM_EVENT, (
            f"{stack}/{lid}"
        )
        assert params.get("MessageGroupId") == EventsV2.SQS_GROUP_FROM_EVENT, f"{stack}/{lid}"


def test_a_lambda_subscriber_keeps_the_classic_rule_semantics(templates):
    """The design prefers subscriber -> queue -> Lambda. A consumer that was a classic
    rule -> Lambda target moves as the same thing: an asynchronous (``EVENT``)
    invoke of one event, so its handler and failure handling do not change. The
    direct-Lambda ratchet records each such target as a decision.

    Forbidden: ``REQUEST_RESPONSE`` (waits at most 30 s) and batches (the handler
    would receive a JSON array).
    """
    offenders = []
    for stack, lid, props in _v2_subscribers(templates):
        invoke = props["InvokeConfiguration"]
        target = invoke["TargetArn"]
        is_lambda = "LambdaParameters" in invoke or ":function:" in json.dumps(target)
        if isinstance(target, dict) and "Fn::GetAtt" in target:
            ref = templates[stack]["Resources"].get(target["Fn::GetAtt"][0], {})
            is_lambda = is_lambda or ref.get("Type") == "AWS::Lambda::Function"
        if not is_lambda:
            continue
        params = invoke.get("LambdaParameters") or {}
        batch = (props.get("BatchConfiguration") or {}).get("MaxBatchSize")
        if params.get("InvocationType") != "EVENT" or batch != 1:
            offenders.append(f"{stack}/{lid}: {params} batch={batch}")
    assert not offenders, offenders


_PSEUDO_PARAMETERS = {
    "AWS::AccountId",
    "AWS::NoValue",
    "AWS::NotificationARNs",
    "AWS::Partition",
    "AWS::Region",
    "AWS::StackId",
    "AWS::StackName",
    "AWS::URLSuffix",
}


def test_no_template_references_a_resource_it_does_not_contain(templates):
    """A ``Ref`` / ``Fn::GetAtt`` to a missing logical id makes a stack undeployable.

    Unit tests do not see it and synth does not fail on it; only CloudFormation
    (or ``cdk synth`` validation, as a warning) does. It is exactly what a construct
    that creates a resource and then removes it leaves behind, for example a rule
    bound to targets (whose queue policies name the rule) and then dropped.
    """
    import re

    dangling = []
    for stack, t in templates.items():
        known = set(t.get("Resources", {})) | set(t.get("Parameters", {})) | _PSEUDO_PARAMETERS
        body = json.dumps(t.get("Resources", {}))
        refs = re.findall(r'"Fn::GetAtt": \["([^"]+)"', body) + re.findall(
            r'"Ref": "([^"]+)"', body
        )
        dangling += [f"{stack}: {r}" for r in sorted(set(refs) - known)]
    assert not dangling, dangling[:20]


def test_every_stacks_subscribers_are_created_one_at_a_time(templates):
    """The bus applies one subscriber create or delete at a time. CloudFormation
    creates independent resources in parallel, so all of a stack's subscribers,
    from any construct, must form one dependency chain."""
    unchained = []
    for stack, t in templates.items():
        resources = t.get("Resources", {})
        subs = {k for k, r in resources.items() if r["Type"] == "AWS::EventsV2::Subscriber"}

        deps: dict[str, set[str]] = {}
        for lid in subs:
            raw = resources[lid].get("DependsOn", [])
            deps[lid] = {d for d in ([raw] if isinstance(raw, str) else raw) if d in subs}
        roots = [k for k in subs if not deps[k]]
        if len(subs) > 1 and (len(roots) != 1 or any(len(d) > 1 for d in deps.values())):
            unchained.append(f"{stack}: {len(subs)} subscribers, {len(roots)} chain roots")
    assert not unchained, unchained


def test_no_filter_embeds_a_cloudformation_intrinsic_as_text(templates):
    """A token resolved too early lands in the filter string as literal
    ``{"Fn::GetAtt": ...}``; the bus rejects it at deploy ("Unrecognized match type").
    A filter that needs a resource reference must be an ``Fn::Join``."""
    offenders = []
    for stack, lid, props in _v2_subscribers(templates):
        for flt in (props.get("FilterConfiguration") or {}).get("Filters", []):
            pattern = flt.get("Pattern")
            parts = (
                [pattern]
                if isinstance(pattern, str)
                else [p for p in (pattern or {}).get("Fn::Join", ["", []])[1] if isinstance(p, str)]
            )
            if any(k in part for part in parts for k in ('"Fn::', '"Ref"')):
                offenders.append(f"{stack}/{lid}")
    assert not offenders, offenders


def test_list_subscribers_is_granted_on_every_resource(templates):
    """``events:ListSubscribers`` names no resource. A grant scoped to the bus or to
    subscriber ARNs is denied at runtime (test deployment: the pipeline deploy worker failed
    every V2 trigger with AccessDeniedException), so it must be granted on ``*``."""
    offenders = []
    for stack, t in templates.items():
        for lid, r in t.get("Resources", {}).items():
            if r["Type"] not in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy", "AWS::IAM::Role"):
                continue
            docs = [r["Properties"].get("PolicyDocument")] + [
                p.get("PolicyDocument") for p in r["Properties"].get("Policies", [])
            ]
            for doc in filter(None, docs):
                for st in doc.get("Statement", []):
                    actions = st.get("Action", [])
                    actions = [actions] if isinstance(actions, str) else actions
                    if st.get("Effect") == "Allow" and "events:ListSubscribers" in actions:
                        if st.get("Resource") not in ("*", ["*"]):
                            offenders.append(f"{stack}/{lid}/{st.get('Sid')}")
    assert not offenders, offenders

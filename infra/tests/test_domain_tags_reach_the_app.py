"""Every Lambda function and CloudWatch alarm in the real app carries a domain tag.

This is the invariant the platform health page stands on. It discovers functions
and alarms by ``medialake:domain`` and reads their metrics by exact name, so an
untagged function is invisible to the timeline — its errors fire its own alarm and
reach no row, which is precisely the symptom this tag was introduced to fix.

Checked against the synthesized app rather than a reconstructed stack set, because
the functions most likely to slip through are the ones no stack file mentions: CDK
provider frameworks, bucket auto-delete handlers, log-retention singletons.

"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from constants import PlatformObservability
from tests.test_ssm_deploy_order import _synthesize_app

TAG = PlatformObservability.TAG_DOMAIN
TYPES = ("AWS::Lambda::Function", "AWS::CloudWatch::Alarm")


@pytest.fixture(scope="module")
def resources(tmp_path_factory) -> list[tuple[str, str, str, dict[str, Any]]]:
    """``(stack, logical_id, type, properties)`` for every function and alarm."""
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("domain_tags"))
    found: list[tuple[str, str, str, dict[str, Any]]] = []
    for name, artifact in manifest["artifacts"].items():
        if artifact["type"] != "aws:cloudformation:stack":
            continue
        template = json.loads((Path(outdir) / artifact["properties"]["templateFile"]).read_text())
        for logical_id, resource in template.get("Resources", {}).items():
            if resource["Type"] in TYPES:
                found.append((name, logical_id, resource["Type"], resource["Properties"]))
    return found


def _domain(properties: dict[str, Any]) -> str | None:
    tags = properties.get("Tags") or []
    return next((tag["Value"] for tag in tags if tag.get("Key") == TAG), None)


def test_the_app_defines_functions_and_alarms_at_all(resources):
    """Guards the guard: an empty scan would make the next test pass vacuously."""
    assert sum(1 for r in resources if r[2] == TYPES[0]) > 100
    assert sum(1 for r in resources if r[2] == TYPES[1]) > 100


def test_every_function_and_alarm_is_tagged_with_a_domain(resources):
    untagged = [f"{stack}/{lid}" for stack, lid, _, props in resources if not _domain(props)]
    assert not untagged, f"{len(untagged)} untagged: {untagged[:10]}"


def test_reattributed_constructs_land_on_their_owning_domain(resources):
    """Functions that live in a stack owned by another domain."""
    by_name = {
        props.get("FunctionName"): _domain(props)
        for _, _, kind, props in resources
        if kind == TYPES[0] and isinstance(props.get("FunctionName"), str)
    }
    prefix = next(n for n in by_name if n and n.endswith("-platform-api")).removesuffix(
        "platform-api"
    )
    assert by_name[f"{prefix}graphsyncworker"] == "entities"
    # Invoked by a Provider in another stack (PipelineHydrationStack), so it must be
    # attributed explicitly rather than found by the per-stack Provider scan.
    assert by_name[f"{prefix}schema-catalog-seeder"] == PlatformObservability.DOMAIN_UNATTRIBUTED
    # The OpenSearch provisioner is a custom-resource handler: deploy-time plumbing.
    assert by_name[f"{prefix}provisionerfn"] == PlatformObservability.DOMAIN_UNATTRIBUTED
    assert by_name[f"{prefix}dlq-escalator"] == "platform_ops"
    assert by_name[f"{prefix}media-api"] == "media"
    assert by_name[f"{prefix}me-api"] == "me"
    # Names that never carried their domain token — the original attribution gap.
    assert by_name[f"{prefix}applyembeddedmetadatafn"] == "assets"
    assert by_name[f"{prefix}pipeline-deploy-worker"] == "pipelines"


def test_per_function_alarms_share_their_functions_domain(resources):
    """The marker on the timeline is attributed by its alarm's tag, so an alarm and
    the function it watches must agree or the marker points at the wrong row."""
    functions = {
        props["FunctionName"]: _domain(props)
        for _, _, kind, props in resources
        if kind == TYPES[0] and isinstance(props.get("FunctionName"), str)
    }
    mismatched = []
    for _, lid, kind, props in resources:
        name = props.get("AlarmName")
        if kind != TYPES[1] or not isinstance(name, str):
            continue
        for suffix in ("-errors", "-throttles"):
            fn = name.removesuffix(suffix)
            if name.endswith(suffix) and fn in functions and functions[fn] != _domain(props):
                mismatched.append((name, functions[fn], _domain(props)))
    assert not mismatched, mismatched[:10]


@pytest.fixture(scope="module")
def queues(tmp_path_factory) -> list[tuple[str, str, dict[str, Any]]]:
    """``(stack, logical_id, properties)`` for every ``AWS::SQS::Queue``.

    Queue domain tags are applied by ``ManagedQueue`` (``infra/constructs/core``),
    a separate code path from ``DomainTagAspect`` — a stack can pass the construct a
    domain string that disagrees with ``STACK_DOMAINS`` with nothing to catch it at
    synth time. ``websocket_transport_stack.py`` did exactly that
    (``domain="websocket-transport"``, a hyphen, against every other spelling's
    underscore), which split one domain into two rows on the timeline: the queue's
    row and the Lambdas'/alarms' row never agreed on an id.
    """
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("queue_domain_tags"))
    found: list[tuple[str, str, dict[str, Any]]] = []
    for name, artifact in manifest["artifacts"].items():
        if artifact["type"] != "aws:cloudformation:stack":
            continue
        template = json.loads((Path(outdir) / artifact["properties"]["templateFile"]).read_text())
        for logical_id, resource in template.get("Resources", {}).items():
            if resource["Type"] == "AWS::SQS::Queue":
                found.append((name, logical_id, resource["Properties"]))
    return found


def test_queue_domain_tags_use_the_same_spelling_as_lambdas_and_alarms(resources, queues):
    """A queue's ``medialake:domain`` must be a value that also appears on at least
    one Lambda or alarm, so the queue's row and the domain's other rows merge into
    one subject instead of silently forking into two ids for the same service."""
    lambda_and_alarm_domains = {
        _domain(props) for _, _, _, props in resources if _domain(props) is not None
    }
    mismatched = [
        (stack, lid, domain)
        for stack, lid, props in queues
        if (domain := _domain(props)) is not None and domain not in lambda_and_alarm_domains
    ]
    assert not mismatched, mismatched[:10]


def test_the_websocket_transport_queue_lands_on_the_websocket_transport_domain(queues):
    """Regression for the hyphen/underscore split above, pinned to the one queue
    that had it."""
    by_logical_id = {lid: _domain(props) for _, lid, props in queues}
    fanout = next(
        (lid for lid in by_logical_id if "RealtimeFanout" in lid and "Dlq" not in lid), None
    )
    if fanout is None:
        # network.private_deployment deploys no WebSocket transport, so the queue is not there.
        pytest.skip("the synthesized app has no WebSocket transport (network.private_deployment)")
    assert by_logical_id[fanout] == "websocket_transport"


def test_deploy_time_plumbing_is_never_attributed_to_a_service(resources):
    """Custom-resource providers, their handlers, and CDK singletons run only during
    a deploy. Attributed to the stack's service they filled every domain page with
    functions no operator owns (119 across the pages on a live deployment)."""
    plumbing = re.compile(
        r"ApiDeployment|Providerframework|LogRetention|AutoDeleteObjects|BucketDeployment|"
        r"AWS679f53fac|BuildTrigger|PollHandler|SeedCR|-seed$|-seed-|seed-provider",
        re.I,
    )
    leaked = [
        (stack, lid, _domain(props))
        for stack, lid, kind, props in resources
        if kind == TYPES[0]
        and plumbing.search(f"{lid} {props.get('FunctionName', '')}")
        and lid not in _RUNTIME_SEEDERS
        and _domain(props) != PlatformObservability.DOMAIN_UNATTRIBUTED
    ]
    assert not leaked, leaked[:10]


# Named like a seeder but not deploy-time: an EventBridge rule invokes it on every
# `TenantCreated`, so it is the service's own runtime worker and keeps its domain.
_RUNTIME_SEEDERS = frozenset({"SeedTenantSearchProfileFn6A6A3816"})


def test_runtime_seeders_stay_attributed_to_their_service(resources):
    """The exemption above is for event-driven seeders only; each must stay on its
    service, not drift into ``build``."""
    by_lid = {lid: _domain(props) for _, lid, kind, props in resources if kind == TYPES[0]}
    assert {lid: by_lid.get(lid) for lid in _RUNTIME_SEEDERS} == {
        "SeedTenantSearchProfileFn6A6A3816": "search"
    }


def test_service_workers_are_not_swept_into_build(resources):
    """The reverse failure: an over-eager rule would hide real workers."""
    by_name = {
        props.get("FunctionName"): _domain(props)
        for _, _, kind, props in resources
        if kind == TYPES[0] and isinstance(props.get("FunctionName"), str)
    }
    prefix = next(n for n in by_name if n and n.endswith("-platform-api")).removesuffix(
        "platform-api"
    )
    for name, domain in {
        "lanemaintenancefn": "assets",
        "applyembeddedmetadatafn": "assets",
        "custom-authorizer": "auth",
        "deprovision-sweeper": "deprovision",
    }.items():
        assert by_name[f"{prefix}{name}"] == domain, name
    # Present unless network.private_deployment left the WebSocket transport out.
    fanout = by_name.get(f"{prefix}realtime-fanout")
    assert fanout in (None, "websocket_transport")

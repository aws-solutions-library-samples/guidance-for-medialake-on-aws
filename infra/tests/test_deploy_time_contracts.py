"""Deploy-time contracts read off the synthesized app.

Two checks that share one synth of the real ``app.py`` (the same subprocess synth
``test_ssm_deploy_order.py`` uses):

1. **Deploy-time name lookups have a deploy-order edge.** A custom resource, or a
   Provider handler Lambda, that names another stack's resource (a table, bucket,
   queue, function, SSM parameter, ...) runs while its own stack deploys. The owning
   stack must be in its ``add_dependency`` closure, or on a fresh account the lookup
   races the creation. test deployment, Oct 31 2026: SearchServiceStack's default-profile
   seed wrote ``{prefix}-{env}-config`` by name, the two stacks had no edge, and the
   seed ran three minutes before ConfigServiceStack created the table.

   Read from the synthesized templates rather than ``app.py`` and the stack
   sources, because a name reaches a deploy-time consumer through construct props,
   ``ResourceNames``/``SSMPaths`` helpers and shared constructs: the templates are
   where every one of those has already been resolved to the literal name. Runtime
   lookups (an API Lambda reading a table on request) are out of scope; they only
   need the resource to exist by the time traffic arrives.

2. **Every Provider handler is covered by the raise-on-failure contract**
   (``custom_resources/test_provider_handlers_raise_on_failure.py``): each
   ``USER_ON_EVENT``/``USER_IS_COMPLETE`` target in the app maps to a HANDLERS or
   EXEMPT entry there.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.custom_resources.test_provider_handlers_raise_on_failure import (
    EXEMPT,
    HANDLERS,
    _inline_sources,
)
from tests.test_ssm_deploy_order import _dependency_closure, _synthesize_app

_REPO = Path(__file__).resolve().parents[2]

#: Resource types whose name a deploy-time consumer can look up, and the property
#: that carries the physical name.
_NAMED = {
    "AWS::DynamoDB::Table": "TableName",
    "AWS::DynamoDB::GlobalTable": "TableName",
    "AWS::S3::Bucket": "BucketName",
    "AWS::S3Vectors::VectorBucket": "VectorBucketName",
    "AWS::S3Tables::TableBucket": "TableBucketName",
    "AWS::SQS::Queue": "QueueName",
    "AWS::SNS::Topic": "TopicName",
    "AWS::Lambda::Function": "FunctionName",
    "AWS::StepFunctions::StateMachine": "StateMachineName",
    "AWS::Events::EventBus": "Name",
    "AWS::Kinesis::Stream": "Name",
    "AWS::OpenSearchService::Domain": "DomainName",
    "AWS::Neptune::DBCluster": "DBClusterIdentifier",
    "AWS::ECS::Cluster": "ClusterName",
    "AWS::ECR::Repository": "RepositoryName",
    "AWS::CodeBuild::Project": "Name",
    "AWS::SSM::Parameter": "Name",
    "AWS::SecretsManager::Secret": "Name",
    "AWS::IAM::Role": "RoleName",
}

#: Resources CloudFormation validates against their target when it creates them, so
#: a by-name reference to another stack's resource fails the create if it races.
_CREATE_TIME_VALIDATED = {
    "AWS::Lambda::EventSourceMapping",
    "AWS::Lambda::Permission",
    "AWS::Pipes::Pipe",
    "AWS::Logs::SubscriptionFilter",
}

#: (reading stack suffix, name without the ``{prefix}-{env}-`` of the reading stack)
#: pairs a stack edge cannot order, with the reason. Unprefixed because the synth
#: takes its prefix from the environment (``ml2`` locally, ``ciprb`` in CI).
#: Adding one to silence a real missing edge is exactly the bug this test catches.
ORDERING_EXEMPT: dict[tuple[str, str], str] = {
    # The OpenSearch provisioner maps the entities API role's ARN into the entities
    # FGAC category's backend_roles: a string in an OpenSearch role mapping, never an
    # IAM call, so it does not need the role to exist. The edge cannot be added:
    # EntityServiceStack depends on DataPlaneStack (it reads the graph and the domain).
    ("DataPlaneStack", "entities-api-role"): (
        "FGAC backend_roles mapping by ARN string; the role's stack is downstream"
    ),
    # The same mapping for the entities indexer's own role (it may delete the search
    # sequence row of an entity that is gone, which the category's role may not).
    ("DataPlaneStack", "entities-indexer-role"): (
        "FGAC backend_roles mapping by ARN string; the role's stack is downstream"
    ),
}


@pytest.fixture(scope="module")
def assembly(tmp_path_factory) -> tuple[dict[str, Any], Path]:
    return _synthesize_app(tmp_path_factory.mktemp("deploy_time_contracts"))


@pytest.fixture(scope="module")
def stacks(assembly) -> dict[str, dict[str, Any]]:
    manifest, _ = assembly
    return {
        name: artifact
        for name, artifact in manifest["artifacts"].items()
        if artifact["type"] == "aws:cloudformation:stack"
    }


@pytest.fixture(scope="module")
def templates(stacks, assembly) -> dict[str, dict[str, Any]]:
    _, outdir = assembly
    return {
        name: json.loads((outdir / artifact["properties"]["templateFile"]).read_text())
        for name, artifact in stacks.items()
    }


def _strings(node: Any):
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _provider_targets(resources: dict[str, Any]) -> dict[str, str]:
    """Logical id of each Provider handler Lambda -> which slot it fills."""
    targets: dict[str, str] = {}
    for resource in resources.values():
        if resource.get("Type") != "AWS::Lambda::Function":
            continue
        env = ((resource.get("Properties") or {}).get("Environment") or {}).get("Variables") or {}
        for slot in ("USER_ON_EVENT_FUNCTION_ARN", "USER_IS_COMPLETE_FUNCTION_ARN"):
            ref = env.get(slot)
            if isinstance(ref, dict) and "Fn::GetAtt" in ref:
                targets[ref["Fn::GetAtt"][0]] = slot
    return targets


def _owners(templates) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for stack, template in templates.items():
        for resource in (template.get("Resources") or {}).values():
            prop = _NAMED.get(resource.get("Type"))
            name = (resource.get("Properties") or {}).get(prop) if prop else None
            if isinstance(name, str) and len(name) > 6:
                owners.setdefault(name, set()).add(stack)
    return owners


def _deploy_time_lookups(templates) -> dict[tuple[str, str], set[str]]:
    """(reading stack, looked-up name) -> where in the reader it appears."""
    owners = _owners(templates)
    # Longest first, and bounded on both sides, so "<prefix>-dev-config" does not match
    # inside "<prefix>-dev-config-history".
    patterns = [
        (name, re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(name) + r"(?![A-Za-z0-9_-])"))
        for name in sorted(owners, key=len, reverse=True)
    ]
    found: dict[tuple[str, str], set[str]] = {}
    for stack, template in templates.items():
        resources = template.get("Resources") or {}
        provider_handlers = _provider_targets(resources)
        for logical_id, resource in resources.items():
            rtype = resource.get("Type", "")
            properties = resource.get("Properties") or {}
            if rtype.startswith("Custom::") or rtype == "AWS::CloudFormation::CustomResource":
                scope = {k: v for k, v in properties.items() if k != "ServiceToken"}
            elif logical_id in provider_handlers:
                scope = (properties.get("Environment") or {}).get("Variables") or {}
            elif rtype in _CREATE_TIME_VALIDATED:
                scope = properties
            else:
                continue
            for text in _strings(scope):
                for name, pattern in patterns:
                    if name in text and pattern.search(text):
                        found.setdefault((stack, name), set()).add(f"{logical_id} ({rtype})")
    return found


def test_the_check_sees_deploy_time_lookups(templates):
    """Guard the guard: the seed that broke a test deployment must be visible to it."""
    lookups = _deploy_time_lookups(templates)
    assert any(
        stack.endswith("-SearchServiceStack") and name.endswith("-config")
        for stack, name in lookups
    ), "the default-search-profile seed's Config table lookup is no longer detected"


def test_every_deploy_time_name_lookup_has_a_deploy_order_edge(stacks, templates):
    owners = _owners(templates)
    violations = []
    for (reader, name), where in sorted(_deploy_time_lookups(templates).items()):
        producing = owners[name]
        if reader in producing or producing & _dependency_closure(stacks, reader):
            continue
        stack_prefix, suffix = reader.rsplit("-", 1)
        if (suffix, name.removeprefix(f"{stack_prefix}-")) in ORDERING_EXEMPT:
            continue
        violations.append(
            f"{reader} looks up {name!r} while it deploys\n"
            f"      in: {', '.join(sorted(where))}\n"
            f"      owned by: {', '.join(sorted(producing))}, which is NOT upstream of it.\n"
            f"      Add `<{suffix}>.add_dependency(<owner>)` in app.py."
        )
    assert not violations, (
        "Deploy-time lookups by name that race their target on a fresh account:\n\n  "
        + "\n\n  ".join(violations)
    )


# --- Every Provider handler is held to the raise-on-failure contract ---------------


def _covered_keys(tmp_path: Path) -> dict[str, str]:
    """Content hash -> HANDLERS/EXEMPT key, for every handler file the contract knows."""
    known: dict[str, str] = {}
    for handler_id, spec in HANDLERS.items():
        if spec["file"].startswith("inline:"):
            continue
        known[hashlib.sha256((_REPO / spec["file"]).read_bytes()).hexdigest()] = handler_id
    for key in EXEMPT:
        if not key.startswith("inline:"):
            known[hashlib.sha256((_REPO / key).read_bytes()).hexdigest()] = key
    return known


def _inline_key(code: str, handler: str) -> str | None:
    sources = dict(_inline_sources())
    function = handler.rsplit(".", 1)[-1]
    for name, source in sources.items():
        if source.strip() == code.strip():
            for handler_id, spec in HANDLERS.items():
                if spec["file"] == f"inline:{name}" and spec.get("function", "handler") == function:
                    return handler_id
            for key in (f"inline:{name}.{function}", f"inline:{name}"):
                if key in EXEMPT:
                    return key
            return None
    return None


def test_every_provider_handler_in_the_app_is_covered(templates, assembly, tmp_path):
    _, outdir = assembly
    known = _covered_keys(tmp_path)
    functions_by_name = {
        (resource.get("Properties") or {}).get("FunctionName"): (stack, logical_id)
        for stack, template in templates.items()
        for logical_id, resource in (template.get("Resources") or {}).items()
        if resource.get("Type") == "AWS::Lambda::Function"
    }
    uncovered = []
    seen = 0
    for stack, template in templates.items():
        resources = template.get("Resources") or {}
        for resource in resources.values():
            if resource.get("Type") != "AWS::Lambda::Function":
                continue
            env = ((resource.get("Properties") or {}).get("Environment") or {}).get(
                "Variables"
            ) or {}
            for slot in ("USER_ON_EVENT_FUNCTION_ARN", "USER_IS_COMPLETE_FUNCTION_ARN"):
                ref = env.get(slot)
                if ref is None:
                    continue
                if isinstance(ref, dict) and "Fn::GetAtt" in ref:
                    target_stack, target_id = stack, ref["Fn::GetAtt"][0]
                else:
                    # Imported by name (Function.from_function_name).
                    text = "".join(_strings(ref))
                    match = next(
                        (v for k, v in functions_by_name.items() if k and text.endswith(k)), None
                    )
                    assert match, f"{stack}: cannot resolve Provider target {text}"
                    target_stack, target_id = match
                target = templates[target_stack]["Resources"][target_id]["Properties"]
                seen += 1
                code = target["Code"]
                if "ZipFile" in code:
                    key = (
                        _inline_key(code["ZipFile"], target["Handler"])
                        if isinstance(code["ZipFile"], str)
                        else None
                    )
                    label = f"inline {target['Handler']}"
                else:
                    module = target["Handler"].rsplit(".", 1)[0].replace(".", "/")
                    asset = outdir / f"asset.{code['S3Key'].split('.')[0]}" / f"{module}.py"
                    key = known.get(hashlib.sha256(asset.read_bytes()).hexdigest())
                    label = str(asset)
                if key is None:
                    uncovered.append(f"{target_stack}::{target_id} ({label})")
    assert seen >= 25, f"found only {seen} Provider handlers; the discovery is broken"
    assert not uncovered, (
        "Provider handlers with no raise-on-failure coverage. Add each to HANDLERS (or "
        "EXEMPT, with the reason) in tests/custom_resources/"
        "test_provider_handlers_raise_on_failure.py:\n  " + "\n  ".join(sorted(set(uncovered)))
    )


# --- Every service that needs a service-linked role gets one before it deploys ----

#: Resource type -> (SLR service principal, does this resource need it?). Only the
#: services whose CREATE fails, or creates its SLR mid-deploy, on an account that
#: never used them. test deployment, Oct 31 2026: the Neptune DBCluster failed on the
#: missing AWSServiceRoleForRDS.
_NEEDS_SLR = {
    "AWS::OpenSearchService::Domain": (
        "opensearchservice.amazonaws.com",
        lambda p: bool(p.get("VPCOptions")),
    ),
    "AWS::Elasticsearch::Domain": ("es.amazonaws.com", lambda p: bool(p.get("VPCOptions"))),
    "AWS::OSIS::Pipeline": ("osis.amazonaws.com", lambda p: True),
    "AWS::Neptune::DBCluster": ("rds.amazonaws.com", lambda p: True),
    "AWS::RDS::DBCluster": ("rds.amazonaws.com", lambda p: True),
    "AWS::RDS::DBInstance": ("rds.amazonaws.com", lambda p: True),
    "AWS::DocDB::DBCluster": ("rds.amazonaws.com", lambda p: True),
    "AWS::ECS::Cluster": ("ecs.amazonaws.com", lambda p: True),
    "AWS::Batch::ComputeEnvironment": (
        "batch.amazonaws.com",
        lambda p: p.get("Type", "MANAGED").upper() == "MANAGED" and not p.get("ServiceRole"),
    ),
    "AWS::ElastiCache::ReplicationGroup": ("elasticache.amazonaws.com", lambda p: True),
    "AWS::ElastiCache::CacheCluster": ("elasticache.amazonaws.com", lambda p: True),
    "AWS::ElastiCache::ServerlessCache": ("elasticache.amazonaws.com", lambda p: True),
    "AWS::EMR::Cluster": ("elasticmapreduce.amazonaws.com", lambda p: True),
    "AWS::EMRServerless::Application": ("ops.emr-serverless.amazonaws.com", lambda p: True),
    "AWS::MemoryDB::Cluster": ("memorydb.amazonaws.com", lambda p: True),
    "AWS::ElasticLoadBalancingV2::LoadBalancer": (
        "elasticloadbalancing.amazonaws.com",
        lambda p: True,
    ),
    "AWS::AutoScaling::AutoScalingGroup": ("autoscaling.amazonaws.com", lambda p: True),
    "AWS::ApplicationAutoScaling::ScalableTarget": (
        "application-autoscaling",  # per-namespace SLRs; only needed without RoleARN
        lambda p: not p.get("RoleARN"),
    ),
    "AWS::BedrockAgentCore::Runtime": (
        "network.bedrock-agentcore.amazonaws.com",
        lambda p: (p.get("NetworkConfiguration") or {}).get("NetworkMode") == "VPC",
    ),
    # A managed private endpoint: AgentCore Gateway builds VPC Lattice resources with
    # AWSServiceRoleForBedrockAgentCoreGatewayNetwork.
    "AWS::BedrockAgentCore::GatewayTarget": (
        "bedrock-agentcore.amazonaws.com",
        lambda p: bool((p.get("PrivateEndpoint") or {}).get("ManagedVpcResource")),
    ),
}


def test_every_service_needing_a_service_linked_role_is_in_the_list(templates):
    from constructs.core.service_linked_roles import (
        DEFAULT_SERVICE_PRINCIPALS,
        PRIVATE_DEPLOYMENT_SERVICE_PRINCIPALS,
    )

    needed: dict[str, set[str]] = {}
    for stack, template in templates.items():
        for logical_id, resource in (template.get("Resources") or {}).items():
            rule = _NEEDS_SLR.get(resource.get("Type"))
            if rule and rule[1](resource.get("Properties") or {}):
                needed.setdefault(rule[0], set()).add(f"{stack}::{logical_id}")
    assert "rds.amazonaws.com" in needed, "the Neptune cluster is no longer detected"
    # network.private_deployment adds a load balancer and network.private_deployment VPC runtimes and
    # Lattice gateway targets, each with its role (CoreStack). Count one as provided only
    # when the synthesized app really creates it, so the check holds for whichever deploy
    # config the app was synthesized with.
    provided = set(DEFAULT_SERVICE_PRINCIPALS) | {
        principal
        for principal in PRIVATE_DEPLOYMENT_SERVICE_PRINCIPALS
        if any(
            f'"AWSServiceName":"{principal}"' in text
            for template in templates.values()
            for text in _strings(template)
        )
    }
    missing = {p: sorted(v) for p, v in needed.items() if p not in provided}
    assert not missing, (
        "Resources whose service-linked role nothing creates before they deploy. Add the "
        "principal to DEFAULT_SERVICE_PRINCIPALS (infra/constructs/core/"
        "service_linked_roles.py) AND to cicd/medialake.yaml's list:\n"
        + "\n".join(f"  {p}: {', '.join(v)}" for p, v in missing.items())
    )


# --- Pipeline hydration runs after every API it imports into ---------------------

#: Where hydration's import destinations are declared (``DESTINATION_SPECS``).
_DESTINATIONS = _REPO / "backend" / "src" / "templates" / "infra" / "destinations.py"
#: Hydration also drives the templates import API itself, which is not a destination.
_HYDRATION_EXTRA_ROOTS = {"templates"}


def _destination_roots() -> dict[str, set[str]]:
    """Top-level API path segment -> the destinations whose routes start with it.

    Parsed from the source with ``ast`` rather than imported: the module is a
    Lambda-flat backend module whose sibling imports do not resolve from infra.
    Every ``*_path`` keyword of every ``DestinationSpec(...)`` counts, so a new
    destination (or a route moved under a new root) is picked up without editing
    this test.
    """
    import ast

    tree = ast.parse(_DESTINATIONS.read_text())
    roots: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "DestinationSpec"):
            continue
        name = next((k.value.value for k in node.keywords if k.arg == "name"), "?")
        for keyword in node.keywords:
            if not (keyword.arg or "").endswith("_path"):
                continue
            for value in ast.walk(keyword.value):
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    segment = value.value.lstrip("/").split("/", 1)[0].split("?", 1)[0]
                    if segment:
                        roots.setdefault(segment, set()).add(name)
    return roots


def _api_root_owners(templates) -> dict[str, set[str]]:
    """Top-level REST API path part -> the stacks that create that resource.

    A top-level resource is an ``AWS::ApiGateway::Resource`` whose parent is not
    another resource in the same template (it is the shared API's root, read
    from SSM).
    """
    owners: dict[str, set[str]] = {}
    for stack, template in templates.items():
        resources = template.get("Resources") or {}
        for resource in resources.values():
            if resource.get("Type") != "AWS::ApiGateway::Resource":
                continue
            props = resource.get("Properties") or {}
            parent = props.get("ParentId")
            if isinstance(parent, dict) and parent.get("Ref") in resources:
                continue
            owners.setdefault(props.get("PathPart"), set()).add(stack)
    return owners


def test_hydration_destinations_are_parsed():
    roots = _destination_roots()
    # A parse that silently found nothing would make the edge check vacuous.
    assert {"pipelines", "prompts", "nodes", "agents", "schemas", "entity-views"} <= set(roots), (
        roots
    )
    assert {"agents", "skills"} <= roots["agents"]


def test_pipeline_hydration_depends_on_every_api_it_imports_into(stacks, templates):
    (hydration,) = [n for n in stacks if n.endswith("-PipelineHydrationStack")]
    upstream = _dependency_closure(stacks, hydration)
    owners = _api_root_owners(templates)
    missing, unowned = [], []
    for root in sorted({*_destination_roots(), *_HYDRATION_EXTRA_ROOTS}):
        serving = owners.get(root, set())
        if not serving:
            unowned.append(root)
            continue
        if not serving & upstream:
            missing.append(f"/{root} served by {', '.join(sorted(serving))}")
    assert not unowned, f"no stack creates the API root for hydration routes: {unowned}"
    assert not missing, (
        "PipelineHydrationStack imports into APIs it is not ordered after; on a "
        "concurrent deploy the import races the route's creation. Add "
        "pipeline_hydration_stack.add_dependency(...) in app.py for:\n  " + "\n  ".join(missing)
    )


# --- Nothing is built on the deploying machine ---------------------------------------


def test_no_docker_image_assets(assembly):
    """Container images are built by CodeBuild during the deploy, never by `cdk deploy`.

    A Docker image asset in the cloud assembly would make every customer deploy need a
    running Docker daemon. See also tests/test_no_local_builds.py.
    """
    _, outdir = assembly
    images = {
        f"{path.name}:{asset_id}"
        for path in outdir.glob("*.assets.json")
        for asset_id in json.loads(path.read_text()).get("dockerImages", {})
    }
    assert not images, f"Docker image assets would build locally: {sorted(images)}"


# --- A private deployment has no WebSocket ------------------------------------------


def _rest_api_is_private(templates) -> bool:
    return any(
        resource.get("Type") == "AWS::ApiGateway::RestApi"
        and "PRIVATE"
        in ((resource.get("Properties") or {}).get("EndpointConfiguration") or {}).get("Types", [])
        for template in templates.values()
        for resource in (template.get("Resources") or {}).values()
    )


def test_a_private_api_deploys_no_websocket(templates):
    """An API Gateway WebSocket API cannot be private, so network.private_deployment leaves it out.

    Holds for whichever deploy config the app was synthesized with: a private REST API
    means no WebSocket stack, no WebSocket API anywhere, and a web app built with no
    WebSocket endpoint (it polls); a public one keeps all three.
    """
    websocket_stacks = [name for name in templates if name.endswith("WebsocketTransportStack")]
    websocket_apis = [
        f"{stack}::{logical_id}"
        for stack, template in templates.items()
        for logical_id, resource in (template.get("Resources") or {}).items()
        if resource.get("Type") == "AWS::ApiGatewayV2::Api"
        and (resource.get("Properties") or {}).get("ProtocolType") == "WEBSOCKET"
    ]
    (ui_stack,) = [name for name in templates if name.endswith("-UIStack")]
    ui_text = json.dumps(templates[ui_stack])
    builds_with_endpoint = "VITE_WS_ENDPOINT" in ui_text

    if _rest_api_is_private(templates):
        assert not websocket_stacks, websocket_stacks
        assert not websocket_apis, websocket_apis
        assert not builds_with_endpoint, "the web app is built with a WebSocket endpoint"
        assert "notifications/websocket-endpoint" not in ui_text
    else:
        assert len(websocket_stacks) == 1
        assert websocket_apis
        assert builds_with_endpoint

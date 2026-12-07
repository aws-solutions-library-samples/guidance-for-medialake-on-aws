"""Pipeline roles never reach a runtime model directly.

A pipeline node calls the Models Service under its tenant identity, and the Models
Service's ``policyRefusal`` is the single place that decides whether a tenant may use a
model. A pipeline role holding a direct invoke on a model endpoint or function, or a
read of the ``models-runtime`` table, would be a second path around that check — and
nothing would fail: the call would just succeed for a tenant the policy refuses.

So this synthesizes every pipeline stack and fails, naming the offending role and
statement, if any IAM document in it grants:

* any ``sagemaker:Invoke*`` action (endpoints are only ever model endpoints here);
* ``lambda:InvokeFunction`` on a resource that reaches ``{prefix}-{env}-model-*`` —
  either by naming it or by a wildcard that would match a model function's ARN;
* a DynamoDB read on a resource that reaches ``{prefix}-{env}-models-runtime``.

Managed policies are scanned as well as role policies, because the pipeline permissions
boundary is the ceiling for the per-pipeline node and ECS task roles the backend
provisioner creates at runtime. Those roles are not in any template, so a boundary that
permitted model invoke is the only place CDK can see that it could happen.
"""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Iterator
from typing import Any

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import ModelRuntime, ResourceNames
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.pipeline_hydration_stack import (
    PipelineHydrationStack,
    PipelineHydrationStackProps,
)
from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps

PREFIX = "mlake"
ENV = "dev"
ACCOUNT = "123456789012"
REGION = "us-east-1"

RUNTIME_PREFIX = ModelRuntime.runtime_name_prefix(ENV, PREFIX)
RUNTIME_TABLE = ResourceNames.table_name(ModelRuntime.TABLE_NAME, ENV, PREFIX)

#: Concrete ARNs of the things a pipeline role must not reach. A granted resource that
#: matches one of these (as an IAM glob) is a finding, however it is spelled.
MODEL_FUNCTION_ARNS = (
    f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{RUNTIME_PREFIX}example",
    f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{RUNTIME_PREFIX}example:live",
)
RUNTIME_TABLE_ARNS = (
    f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{RUNTIME_TABLE}",
    f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{RUNTIME_TABLE}/index/location-index",
)
DYNAMODB_READS = (
    "dynamodb:GetItem",
    "dynamodb:BatchGetItem",
    "dynamodb:Query",
    "dynamodb:Scan",
    "dynamodb:PartiQLSelect",
)

_PSEUDO = {
    "AWS::Region": REGION,
    "AWS::AccountId": ACCOUNT,
    "AWS::Partition": "aws",
    "AWS::URLSuffix": "amazonaws.com",
}


def _render(value: Any) -> str:
    """Flatten a policy value to a string: pseudo refs resolved, other tokens named.

    An unresolved ``Ref``/``GetAtt`` (an SSM parameter, a resource) renders as
    ``{token:<id>}`` — never as a wildcard, so it cannot manufacture a finding, and never
    dropped, so a token sitting next to ``-model-`` in an ``Fn::Join`` still shows.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ",".join(_render(v) for v in value)
    if isinstance(value, dict):
        if "Ref" in value:
            return _PSEUDO.get(value["Ref"], "{token:" + str(value["Ref"]) + "}")
        if "Fn::Join" in value:
            separator, parts = value["Fn::Join"]
            return separator.join(_render(p) for p in parts)
        if "Fn::GetAtt" in value:
            return "{token:" + ".".join(map(str, value["Fn::GetAtt"])) + "}"
        if "Fn::Sub" in value:
            sub = value["Fn::Sub"]
            text = sub if isinstance(sub, str) else sub[0]
            for name, resolved in _PSEUDO.items():
                text = text.replace("${" + name + "}", resolved)
            return text
        return json.dumps(value, sort_keys=True)
    return str(value)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _documents(template: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """``(owner, logical id, policy document)`` for every IAM document in a template."""
    for logical_id, resource in template.get("Resources", {}).items():
        kind = resource.get("Type")
        props = resource.get("Properties", {})
        if kind == "AWS::IAM::Policy":
            owner = ",".join(_render(r) for r in props.get("Roles", [])) or logical_id
            yield owner, logical_id, props["PolicyDocument"]
        elif kind == "AWS::IAM::ManagedPolicy":
            name = _render(props.get("ManagedPolicyName", logical_id))
            yield f"managed policy {name}", logical_id, props["PolicyDocument"]
        elif kind == "AWS::IAM::Role":
            for inline in props.get("Policies", []):
                yield f"role {logical_id}", logical_id, inline["PolicyDocument"]


def _action_matches(granted: str, action: str) -> bool:
    return fnmatch.fnmatchcase(action.lower(), granted.lower())


def _grants(statement: dict[str, Any], action: str) -> bool:
    if statement.get("Effect") != "Allow":
        return False
    if "NotAction" in statement:
        # "every action except these" grants `action` unless it is excluded.
        return not any(_action_matches(a, action) for a in _as_list(statement["NotAction"]))
    return any(_action_matches(a, action) for a in _as_list(statement.get("Action")))


def _resources(statement: dict[str, Any]) -> list[str]:
    if "NotResource" in statement:
        # "everything except" reaches the models unless it names them; treat as `*`.
        return ["*"]
    return [_render(r) for r in _as_list(statement.get("Resource"))]


def _reaches(resource: str, targets: tuple[str, ...], marker: str) -> bool:
    """True when ``resource`` names ``marker`` or is a glob matching a target ARN."""
    if marker in resource:
        return True
    return any(fnmatch.fnmatchcase(target, resource) for target in targets)


def _findings(template: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for owner, logical_id, document in _documents(template):
        for statement in _as_list(document.get("Statement")):
            where = f"{owner} ({logical_id}) Sid={statement.get('Sid')!r}"
            resources = _resources(statement)
            for action in ("sagemaker:InvokeEndpoint", "sagemaker:InvokeEndpointAsync"):
                if _grants(statement, action):
                    found.append(f"{where} grants {action} on {resources}")
            if _grants(statement, "lambda:InvokeFunction"):
                hits = [r for r in resources if _reaches(r, MODEL_FUNCTION_ARNS, RUNTIME_PREFIX)]
                if hits:
                    found.append(f"{where} grants lambda:InvokeFunction on model functions {hits}")
            for action in DYNAMODB_READS:
                if not _grants(statement, action):
                    continue
                hits = [r for r in resources if _reaches(r, RUNTIME_TABLE_ARNS, RUNTIME_TABLE)]
                if hits:
                    found.append(f"{where} grants {action} on the models-runtime table {hits}")
    return found


def _app_env() -> tuple[App, Environment]:
    app = App()
    env = Environment(account=ACCOUNT, region=REGION)
    CoreStack(
        app, f"Core-{ENV}", props=CoreStackProps(environment=ENV, resource_prefix=PREFIX), env=env
    )
    return app, env


@pytest.fixture(scope="module")
def pipeline_templates() -> dict[str, dict[str, Any]]:
    app, env = _app_env()
    pipelines = PipelinesServiceStack(
        app,
        f"Pipelines-{ENV}",
        props=PipelinesServiceStackProps(
            environment=ENV, resource_prefix=PREFIX, event_bus_name=f"{PREFIX}-{ENV}-events"
        ),
        env=env,
    )
    hydration = PipelineHydrationStack(
        app,
        f"PipelineHydration-{ENV}",
        props=PipelineHydrationStackProps(environment=ENV, resource_prefix=PREFIX),
        env=env,
    )
    return {
        "PipelinesServiceStack": Template.from_stack(pipelines).to_json(),
        "PipelineHydrationStack": Template.from_stack(hydration).to_json(),
    }


@pytest.mark.parametrize("stack", ["PipelinesServiceStack", "PipelineHydrationStack"])
def test_no_pipeline_role_can_invoke_a_model_or_read_the_runtime_table(
    pipeline_templates: dict[str, dict[str, Any]], stack: str
) -> None:
    template = pipeline_templates[stack]
    assert any(True for _ in _documents(template)), f"{stack} has no IAM documents to check"
    findings = _findings(template)
    assert not findings, (
        f"{stack}: a pipeline role can reach a runtime model directly, bypassing the "
        "Models Service and its policyRefusal check. Pipelines call the "
        "Models API under their tenant identity instead. Offending grants:\n  "
        + "\n  ".join(findings)
    )


def test_the_permissions_boundary_is_among_what_is_scanned(
    pipeline_templates: dict[str, dict[str, Any]],
) -> None:
    """The boundary caps the node roles the provisioner creates at runtime; if it ever
    stopped being a ManagedPolicy in this template, the check above would silently stop
    covering those roles."""
    owners = [owner for owner, _, _ in _documents(pipeline_templates["PipelinesServiceStack"])]
    assert any("pipeline-perms-boundary" in owner for owner in owners), owners


class TestTheGuardrailCatchesWhatItClaimsTo:
    """The detector is only worth its passing result if it fails on each shape."""

    @staticmethod
    def _template(statement: dict[str, Any]) -> dict[str, Any]:
        return {
            "Resources": {
                "Policy": {
                    "Type": "AWS::IAM::Policy",
                    "Properties": {
                        "Roles": [{"Ref": "NodeRole"}],
                        "PolicyDocument": {"Statement": [{"Effect": "Allow", **statement}]},
                    },
                }
            }
        }

    @pytest.mark.parametrize(
        "statement",
        [
            {"Action": "sagemaker:InvokeEndpointAsync", "Resource": "*"},
            {"Action": "sagemaker:*", "Resource": "arn:aws:sagemaker:::endpoint/x"},
            {
                "Action": "lambda:InvokeFunction",
                "Resource": {
                    "Fn::Join": [
                        "",
                        [
                            "arn:aws:lambda:",
                            {"Ref": "AWS::Region"},
                            ":",
                            {"Ref": "AWS::AccountId"},
                            f":function:{RUNTIME_PREFIX}*:live",
                        ],
                    ]
                },
            },
            {"Action": "lambda:*", "Resource": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:*"},
            {"Action": "dynamodb:Query", "Resource": f"arn:aws:dynamodb:*:*:table/{RUNTIME_TABLE}"},
            {"Action": "dynamodb:*", "Resource": f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/*"},
        ],
    )
    def test_a_direct_grant_is_reported(self, statement: dict[str, Any]) -> None:
        findings = _findings(self._template(statement))
        assert findings and "NodeRole" in findings[0], findings

    @pytest.mark.parametrize(
        "statement",
        [
            {
                "Action": "lambda:InvokeFunction",
                "Resource": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{PREFIX}-{ENV}-pipe-*",
            },
            {
                "Action": "dynamodb:GetItem",
                "Resource": f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{PREFIX}-{ENV}-pipelines",
            },
            {"Action": "sagemaker:DescribeEndpoint", "Resource": "*"},
        ],
    )
    def test_an_unrelated_grant_is_not(self, statement: dict[str, Any]) -> None:
        assert _findings(self._template(statement)) == []

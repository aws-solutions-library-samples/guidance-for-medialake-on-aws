"""Every CDK-defined Lambda's execution role is tagged a platform service caller.

The custom authorizer accepts a caller proof for a platform service only from a
role tagged ``MediaLakeServiceCaller=true`` (service-caller-proof design, section
9). Roles the deploy creates for code it does not own at synth time (agent
runtimes here; pipeline nodes and connectors at run time) must not carry it.
Checked on the synthesized output, nested stacks included.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from constructs.compute.service_caller_tags import SERVICE_CALLER_TAG
from tests.test_ssm_deploy_order import _synthesize_app


@pytest.fixture(scope="module")
def templates(tmp_path_factory) -> list[tuple[str, dict[str, Any]]]:
    _manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("service_caller_tags"))
    return [(f.name, json.loads(f.read_text())) for f in Path(outdir).glob("*.template.json")]


def _ref(value: Any) -> str | None:
    """The logical id a role reference points at in the same template, if any."""
    if isinstance(value, dict):
        if "Fn::GetAtt" in value:
            return value["Fn::GetAtt"][0]
        if "Ref" in value:
            return value["Ref"]
    return None


def _tags(resource: dict[str, Any]) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in resource.get("Properties", {}).get("Tags") or []}


#: Roles that run only CDK's own framework code (custom-resource provider frameworks,
#: S3 auto-delete, log retention). They never call the Media Lake API, so they stay
#: untagged rather than gain a platform identity they do not use.
_CDK_FRAMEWORK_ROLES = (
    "SharedCrProviderFrameworkRole",
    "CustomS3AutoDeleteObjectsCustomResourceProviderRole",
    "LogRetentionaae0aa3c5b4d4f87b02d85b201efdd8a",
)


def test_every_lambda_role_is_tagged(templates) -> None:
    checked, untagged = 0, []
    for name, template in templates:
        resources = template.get("Resources") or {}
        for lid, res in resources.items():
            if res["Type"] != "AWS::Lambda::Function":
                continue
            role_id = _ref(res["Properties"].get("Role"))
            role = resources.get(role_id or "")
            if not role or role["Type"] != "AWS::IAM::Role":
                continue  # an imported or cross-stack role: tagged where it is defined
            if role_id.startswith(_CDK_FRAMEWORK_ROLES):
                assert SERVICE_CALLER_TAG not in _tags(role), f"{name}/{role_id}"
                continue
            checked += 1
            if _tags(role).get(SERVICE_CALLER_TAG) != "true":
                untagged.append(f"{name}/{lid} -> {role_id}")
    assert checked > 100, "the synthesized app has fewer Lambda roles than expected"
    assert untagged == [], f"Lambda roles without {SERVICE_CALLER_TAG}=true: {untagged[:10]}"


def test_agent_runtime_roles_are_not_tagged(templates) -> None:
    runtime_roles, tagged = 0, []
    for name, template in templates:
        resources = template.get("Resources") or {}
        for lid, res in resources.items():
            if res["Type"] != "AWS::BedrockAgentCore::Runtime":
                continue
            role_id = _ref(res["Properties"].get("RoleArn"))
            role = resources.get(role_id or "")
            if not role:
                continue
            runtime_roles += 1
            if SERVICE_CALLER_TAG in _tags(role):
                tagged.append(f"{name}/{lid} -> {role_id}")
    assert runtime_roles >= 1
    assert tagged == []


def test_shared_lambda_roles_made_in_another_stack_are_tagged(templates) -> None:
    # The OpenSearch FGAC category roles are made in DataPlaneStack and imported by
    # the Lambdas of other stacks (pipelines, search, templates, agents, ...), so the
    # aspect never meets them next to a function.
    roles = [
        (name, lid, res)
        for name, template in templates
        for lid, res in (template.get("Resources") or {}).items()
        if res["Type"] == "AWS::IAM::Role" and "CategoryRole" in lid
    ]
    assert len(roles) >= 5
    untagged = [f"{n}/{lid}" for n, lid, r in roles if _tags(r).get(SERVICE_CALLER_TAG) != "true"]
    assert untagged == []

"""The pipeline permissions boundary must fit IAM's managed-policy size limit.

IAM rejects a managed policy document longer than 6,144 characters (whitespace
excluded), and the deploy then fails on the boundary update. The boundary measured
5,980 characters on a dev environment before the MediaConvert and completion-buffer
statements were added, so the margin is small and a new statement can push it over.

The template only holds tokens for the values that make the document long (table
ARNs, SSM-resolved role ARNs and bucket names), so this test renders the document
with worst-case-length strings in their place, in the longest commercial Region
name, with ``@aws-cdk/aws-iam:minimizePolicies`` on as ``cdk.json`` sets it (that
flag merges the Sid-less statements), and asserts the compact JSON fits. It runs
with the default names and with the longest allowed ones: a 10-character resource
prefix (``RESOURCE_PREFIX_PATTERN``) and a 4-character environment
(``validate_environments``), because both appear in many of the boundary's ARNs.

"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from constants import IAM
from tests.stacks.test_pipelines_service_stack import _create_stack

#: IAM's limit on a managed policy document.
IAM_MANAGED_POLICY_MAX_CHARS = IAM.MANAGED_POLICY_MAX_CHARS

_REGION = "ap-southeast-2"
_ACCOUNT = "123456789012"
_TABLE_ARN = f"arn:aws:dynamodb:{_REGION}:{_ACCOUNT}:table/" + "t" * 40
#: An SSM-resolved role ARN at 100 characters.
_ROLE_ARN = (f"arn:aws:iam::{_ACCOUNT}:role/" + "r" * 100)[:100]
#: S3's maximum bucket name length.
_BUCKET_NAME = "b" * 63

#: (resource prefix, environment): the default names, and the longest allowed.
_NAMINGS = [("mlake", "dev"), ("abcdefghij", "abcd")]


@pytest.fixture(scope="module", params=_NAMINGS, ids=lambda n: f"{n[0]}-{n[1]}")
def naming(request) -> tuple[str, str]:
    return request.param


@pytest.fixture(scope="module")
def template(naming):
    resource_prefix, environment = naming
    return _create_stack(
        environment=environment,
        resource_prefix=resource_prefix,
        region=_REGION,
        context={"@aws-cdk/aws-iam:minimizePolicies": True},
    )


def _boundary_name(naming: tuple[str, str]) -> str:
    resource_prefix, environment = naming
    return f"{resource_prefix}-{environment}-pipeline-perms-boundary"


def _ssm_value(path: str) -> str:
    return _BUCKET_NAME if "bucket" in path else _ROLE_ARN


def _render(node: Any, parameters: dict[str, Any]) -> Any:
    """Replace every token in ``node`` with a worst-case-length string."""
    if isinstance(node, list):
        return [_render(item, parameters) for item in node]
    if isinstance(node, str):
        return re.sub(r"\{\{resolve:ssm:([^}]+)\}\}", lambda m: _ssm_value(m.group(1)), node)
    if not isinstance(node, dict):
        return node
    if set(node) == {"Ref"}:
        ref = node["Ref"]
        pseudo = {"AWS::Region": _REGION, "AWS::AccountId": _ACCOUNT, "AWS::Partition": "aws"}
        if ref in pseudo:
            return pseudo[ref]
        default = parameters.get(ref, {}).get("Default")
        assert default is not None, f"unresolvable Ref {ref!r} in the boundary"
        return _ssm_value(default)
    if set(node) == {"Fn::GetAtt"}:
        assert node["Fn::GetAtt"][1] == "Arn", node
        return _TABLE_ARN
    if set(node) == {"Fn::Join"}:
        sep, parts = node["Fn::Join"]
        return sep.join(_render(part, parameters) for part in parts)
    if set(node) == {"Fn::Sub"}:
        body = node["Fn::Sub"]
        variables: dict[str, Any] = {}
        if isinstance(body, list):
            body, variables = body
        rendered = {k: _render(v, parameters) for k, v in variables.items()}

        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in rendered:
                return rendered[name]
            return _render({"Ref": name}, parameters)

        return re.sub(r"\$\{([^}!]+)\}", _sub, body)
    return {key: _render(value, parameters) for key, value in node.items()}


def _boundary_document(template, naming: tuple[str, str]) -> dict[str, Any]:
    name = _boundary_name(naming)
    for res in template.find_resources("AWS::IAM::ManagedPolicy").values():
        if res["Properties"].get("ManagedPolicyName") == name:
            return res["Properties"]["PolicyDocument"]
    raise AssertionError(f"{name} not found")


def test_the_boundary_fits_the_iam_managed_policy_limit(template, naming):
    parameters = template.to_json().get("Parameters", {})
    rendered = _render(_boundary_document(template, naming), parameters)
    text = json.dumps(rendered, separators=(",", ":"))

    assert "Fn::" not in text and '"Ref"' not in text, "a token was left unrendered"
    assert len(text) <= IAM_MANAGED_POLICY_MAX_CHARS, (
        f"the pipeline permissions boundary renders at {len(text)} characters in "
        f"{_REGION} with prefix/env {naming}, over IAM's "
        f"{IAM_MANAGED_POLICY_MAX_CHARS}-character limit; headroom to the limit is "
        f"{IAM_MANAGED_POLICY_MAX_CHARS - len(text)} characters"
    )
    print(
        f"pipeline perms boundary {naming}: {len(text)} of "
        f"{IAM_MANAGED_POLICY_MAX_CHARS} characters "
        f"(headroom {IAM_MANAGED_POLICY_MAX_CHARS - len(text)})"
    )


def test_the_sid_less_star_statements_are_merged(template, naming):
    """The size budget depends on minimizePolicies merging the Sid-less '*' statements."""
    statements = _boundary_document(template, naming)["Statement"]
    star_sidless = [s for s in statements if "Sid" not in s and s.get("Resource") == "*"]
    assert len(star_sidless) == 1, star_sidless

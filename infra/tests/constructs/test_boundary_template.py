"""Tests for the permissions-boundary template renderer.

A wrong boundary must fail ``cdk synth``, never a deploy, so every mismatch
between a template and the values CDK passes is a ``ValueError``.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Stack, Token
from aws_cdk import aws_iam as iam
from aws_cdk.assertions import Template

import constructs.core.boundary_template as bt
from constants import ConfigService, ConnectorService
from repo_paths import REPO_ROOT

TEMPLATE = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "Queues",
            "Effect": "Allow",
            "Action": ["sqs:SendMessage"],
            "Resource": ["arn:aws:sqs:*:{{Account}}:{{Stem}}-connector-*"],
        }
    ],
}


@pytest.fixture
def template_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "repo_path", lambda *parts: str(tmp_path.joinpath(*parts)))
    return tmp_path


def _write(directory, text, name="boundary.json"):
    (directory / name).write_text(text, encoding="utf-8")
    return name


def test_substitutes_every_placeholder(template_dir):
    name = _write(template_dir, json.dumps(TEMPLATE))
    doc = bt.render_boundary_json(name, {"Account": "111122223333", "Stem": "ml-dev"})
    assert doc["Statement"][0]["Resource"] == ["arn:aws:sqs:*:111122223333:ml-dev-connector-*"]


def test_a_placeholder_without_a_value_fails(template_dir):
    name = _write(template_dir, json.dumps(TEMPLATE))
    with pytest.raises(ValueError, match="no value"):
        bt.render_boundary_json(name, {"Account": "111122223333"})


def test_an_unused_value_fails(template_dir):
    name = _write(template_dir, json.dumps(TEMPLATE))
    with pytest.raises(ValueError, match="not used"):
        bt.render_boundary_json(name, {"Account": "1", "Stem": "s", "Extra": "x"})


def test_invalid_json_fails(template_dir):
    name = _write(template_dir, '{"Version": "2012-10-17", "Statement": [')
    with pytest.raises(ValueError, match="invalid JSON"):
        bt.render_boundary_json(name, {})


def test_an_empty_statement_list_fails(template_dir):
    name = _write(template_dir, '{"Version": "2012-10-17", "Statement": []}')
    with pytest.raises(ValueError, match="Statement"):
        bt.render_boundary_json(name, {})


def test_a_missing_file_fails(template_dir):
    with pytest.raises(ValueError, match="not found"):
        bt.render_boundary_json("absent.json", {})


def test_cdk_token_values_resolve_in_the_synthesized_policy(template_dir):
    name = _write(template_dir, json.dumps(TEMPLATE))
    stack = Stack(App(), "BoundaryTokens")
    iam.ManagedPolicy(
        stack,
        "Boundary",
        document=bt.render_boundary_document(
            name, {"Account": Token.as_string(stack.account), "Stem": "ml-dev"}
        ),
    )
    policy = next(
        iter(Template.from_stack(stack).find_resources("AWS::IAM::ManagedPolicy").values())
    )
    resource = policy["Properties"]["PolicyDocument"]["Statement"][0]["Resource"]
    assert resource == {
        "Fn::Join": ["", ["arn:aws:sqs:*:", {"Ref": "AWS::AccountId"}, ":ml-dev-connector-*"]]
    }


@pytest.mark.parametrize(
    "path",
    [ConnectorService.ROLE_BOUNDARY_TEMPLATE, ConfigService.SATELLITE_ROLE_BOUNDARY_TEMPLATE],
)
def test_the_shipped_templates_exist_and_use_placeholders(path):
    text = (REPO_ROOT / path).read_text(encoding="utf-8")
    assert "{{Account}}" in text and "{{Stem}}" in text


def test_a_list_value_replaces_a_whole_list_element(template_dir):
    doc = {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": "s3:GetObject", "NotResource": ["{{Excluded}}"]}
        ],
    }
    name = _write(template_dir, json.dumps(doc))
    rendered = bt.render_boundary_json(name, {"Excluded": ["arn:aws:s3:::a-*", "arn:aws:s3:::b-*"]})
    assert rendered["Statement"][0]["NotResource"] == ["arn:aws:s3:::a-*", "arn:aws:s3:::b-*"]


def test_a_list_value_anywhere_else_fails(template_dir):
    name = _write(template_dir, json.dumps(TEMPLATE).replace("{{Stem}}", "x{{Stem}}"))
    with pytest.raises(ValueError, match="whole list element"):
        bt.render_boundary_json(name, {"Account": "1", "Stem": ["a"]})

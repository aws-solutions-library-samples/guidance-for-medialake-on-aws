"""CDK template assertion tests for EncryptedTopic.

Every SNS topic in the platform is built through EncryptedTopic so it is
KMS-encrypted and refuses non-TLS publishes. These tests pin that, the explicit
CloudWatch publish grant, and that switching an existing topic to the construct
keeps its logical id (no CloudFormation replacement of a named topic).
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Stack
from aws_cdk import aws_kms as kms
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Template

from constructs.core import EncryptedTopic

ACCOUNT = "111111111111"


def _stack() -> tuple[Stack, kms.Key]:
    stack = Stack(App(), "TestStack", env={"account": ACCOUNT, "region": "us-east-1"})
    return stack, kms.Key(stack, "Key")


def _template(**kwargs) -> Template:
    stack, key = _stack()
    EncryptedTopic(stack, "T", master_key=key, **kwargs)
    return Template.from_stack(stack)


def _statements(template: Template) -> list[dict]:
    policies = template.find_resources("AWS::SNS::TopicPolicy")
    assert len(policies) == 1
    (policy,) = policies.values()
    return policy["Properties"]["PolicyDocument"]["Statement"]


def _cloudwatch_statements(template: Template) -> list[dict]:
    return [
        s
        for s in _statements(template)
        if isinstance(s.get("Principal"), dict)
        and s["Principal"].get("Service") == "cloudwatch.amazonaws.com"
    ]


def test_topic_is_encrypted_with_the_given_key():
    topics = _template().find_resources("AWS::SNS::Topic")
    (topic,) = topics.values()
    assert "KmsMasterKeyId" in topic["Properties"]


def test_topic_policy_denies_non_tls_publishes():
    deny = [s for s in _statements(_template()) if s["Effect"] == "Deny"]
    assert deny
    assert deny[0]["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}


def test_cloudwatch_alarms_may_publish_from_this_account_when_asked():
    (statement,) = _cloudwatch_statements(_template(allow_cloudwatch_alarms=True))
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == "sns:Publish"
    assert statement["Condition"] == {"StringEquals": {"aws:SourceAccount": ACCOUNT}}


def test_no_cloudwatch_grant_by_default():
    assert _cloudwatch_statements(_template()) == []


def test_logical_id_matches_a_plain_topic():
    stack, key = _stack()
    encrypted = EncryptedTopic(stack, "T", master_key=key)
    plain_stack = Stack(App(), "PlainStack")
    plain = sns.Topic(plain_stack, "T")
    assert stack.get_logical_id(encrypted.node.default_child) == plain_stack.get_logical_id(
        plain.node.default_child
    )


def test_enforce_ssl_cannot_be_passed():
    stack, key = _stack()
    with pytest.raises(ValueError, match="enforce_ssl"):
        EncryptedTopic(stack, "T", master_key=key, enforce_ssl=False)


def test_master_key_is_required():
    stack, _ = _stack()
    with pytest.raises(ValueError, match="master_key"):
        EncryptedTopic(stack, "T", master_key=None)

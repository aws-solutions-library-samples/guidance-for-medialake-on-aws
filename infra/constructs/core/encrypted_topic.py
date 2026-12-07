"""SNS topics that are always KMS-encrypted and refuse plain-HTTP publishes.

Every topic in the platform is built through :class:`EncryptedTopic`, so a new
topic cannot be left unencrypted at rest or open to non-TLS publishes by
forgetting an argument. A test (``test_no_raw_sns_topic_outside_the_construct``)
rejects ``sns.Topic(`` anywhere else in the infra sources.

It subclasses ``sns.Topic`` instead of wrapping one on purpose: a wrapper would
add a construct path segment, which changes the topic's logical id, and
CloudFormation would then replace the topic. Named topics (``connector-health``,
the platform alarm topic) would fail that replacement on a name conflict.

``enforce_ssl`` creates a topic policy, and a topic policy replaces the default
one SNS attaches to a new topic. A topic that CloudWatch alarms publish to
therefore passes ``allow_cloudwatch_alarms=True``, which states that grant
explicitly instead of relying on the default. CloudWatch also needs the KMS key
to allow it; CoreStack's key policy does that for the platform key.
"""

from __future__ import annotations

from typing import Any

from aws_cdk import Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_sns as sns

from constructs._cdk import Construct


class EncryptedTopic(sns.Topic):
    """An ``sns.Topic`` with a KMS key and a TLS-only topic policy, always."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        master_key: kms.IKey,
        allow_cloudwatch_alarms: bool = False,
        **kwargs: Any,
    ) -> None:
        if "enforce_ssl" in kwargs:
            raise ValueError("EncryptedTopic always sets enforce_ssl=True; do not pass it")
        if master_key is None:
            raise ValueError("EncryptedTopic needs a master_key")
        super().__init__(scope, construct_id, master_key=master_key, enforce_ssl=True, **kwargs)
        if allow_cloudwatch_alarms:
            self.add_to_resource_policy(
                iam.PolicyStatement(
                    sid="AllowCloudWatchAlarmsToPublish",
                    principals=[iam.ServicePrincipal("cloudwatch.amazonaws.com")],
                    actions=["sns:Publish"],
                    resources=[self.topic_arn],
                    conditions={"StringEquals": {"aws:SourceAccount": Stack.of(self).account}},
                )
            )

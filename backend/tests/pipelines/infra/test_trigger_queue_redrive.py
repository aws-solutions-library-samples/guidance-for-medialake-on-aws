"""The standard trigger queue's redrive budget, on a new queue and on an existing one.

The event source mapping receives some messages without invoking the function, so at a
``maxReceiveCount`` of 3 held single-flight starts reached the trigger DLQ unprocessed
(a test deployment). The budget is 5, and a queue made by an earlier deploy is raised to it,
because ``CreateQueue`` never changes an existing queue's attributes.
"""

from __future__ import annotations

import json

import boto3
from moto import mock_aws

from pipelines.infra.provisioner import PipelineProvisioner

REGION = "us-east-1"
ACCOUNT = "123456789012"


def _provisioner(sqs) -> PipelineProvisioner:
    return PipelineProvisioner(
        region=REGION,
        account_id=ACCOUNT,
        resource_prefix="mlake",
        environment="dev9",
        sfn_client=object(),
        lambda_client=object(),
        iam_client=object(),
        sqs_client=sqs,
        events_client=object(),
        s3_client=object(),
    )


def _redrive(sqs, url: str) -> dict:
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["RedrivePolicy"])
    return json.loads(attrs["Attributes"]["RedrivePolicy"])


def test_the_trigger_queue_budget_is_five():
    assert PipelineProvisioner.TRIGGER_MAX_RECEIVE_COUNT == 5


@mock_aws
def test_an_existing_queue_takes_the_new_redrive_policy():
    sqs = boto3.client("sqs", region_name=REGION)
    dlq_arn = sqs.get_queue_attributes(
        QueueUrl=sqs.create_queue(QueueName="mlake-dev9-pipe-x-dlq")["QueueUrl"],
        AttributeNames=["QueueArn"],
    )["Attributes"]["QueueArn"]
    old = {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": 3}
    url = sqs.create_queue(
        QueueName="mlake-dev9-pipe-x",
        Attributes={
            "VisibilityTimeout": "300",
            "MessageRetentionPeriod": "1209600",
            "RedrivePolicy": json.dumps(old),
        },
    )["QueueUrl"]

    new = {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": 5}
    got_url, _ = _provisioner(sqs)._create_sqs_queue("mlake-dev9-pipe-x", redrive_policy=new)

    assert got_url == url
    assert _redrive(sqs, url)["maxReceiveCount"] == 5


@mock_aws
def test_a_new_queue_is_created_with_the_redrive_policy():
    sqs = boto3.client("sqs", region_name=REGION)
    dlq_arn = sqs.get_queue_attributes(
        QueueUrl=sqs.create_queue(QueueName="mlake-dev9-pipe-y-dlq")["QueueUrl"],
        AttributeNames=["QueueArn"],
    )["Attributes"]["QueueArn"]
    policy = {"deadLetterTargetArn": dlq_arn, "maxReceiveCount": 5}
    url, _ = _provisioner(sqs)._create_sqs_queue("mlake-dev9-pipe-y", redrive_policy=policy)
    assert _redrive(sqs, url)["maxReceiveCount"] == 5

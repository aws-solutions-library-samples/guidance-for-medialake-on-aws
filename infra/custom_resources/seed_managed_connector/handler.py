"""CloudFormation Custom Resource: seed the managed intake connector.

The connectors stack owns the connector that watches the platform's uploads bucket.
This resource asks the connectors domain's provisioning worker to create (or refresh)
it and provision its Worker: ``{"action": "seed_managed_intake", ...}``. The worker
writes the record, its storage registration and ``ConnectorCreated`` in one
transaction (``backend/src/connectors/api/managed_intake.py``) — the same repository
path as ``POST /connectors`` — and nothing outside the connectors domain touches its
table.

Fired, not awaited: building a Worker, queues, a route, a role, an alarm and an
inventory configuration takes longer than a custom resource should hold a deployment
open. The worker is idempotent, so a redelivery or a second deploy changes nothing.

On Delete nothing happens: the connector is retained, because deleting it would orphan
every asset registered through it.
"""

import json
import logging

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

lambda_client = boto3.client("lambda")


def handler(event, context):  # noqa: ARG001
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    tenant_id = props.get("DefaultTenantId", "default")
    physical_resource_id = f"seed-managed-connector-{tenant_id}"
    if request_type == "Delete":
        logger.info("Delete request: the managed intake connector is retained")
        return {"PhysicalResourceId": physical_resource_id}

    bucket_name = props.get("UploadsBucketName", "")
    if not bucket_name:
        raise ValueError("UploadsBucketName is required to seed the managed intake connector")
    payload = {
        "action": "seed_managed_intake",
        "tenantId": tenant_id,
        "bucketName": bucket_name,
        "bucketRegion": props.get("BucketRegion", "us-east-1"),
        "seedRevision": str(props.get("SeedRevision", "1")),
        "userId": "cdk-seed",
    }
    logger.info("Seeding the managed intake connector on %s", bucket_name)
    lambda_client.invoke(
        FunctionName=props["ProvisioningWorkerArn"],
        InvocationType="Event",
        Payload=json.dumps(payload),
    )
    return {"PhysicalResourceId": physical_resource_id}

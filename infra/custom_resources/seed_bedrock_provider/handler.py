"""CloudFormation Custom Resource handler for seeding IAM-authenticated providers.

Seeds the provider records that need no tenant credential — the ones this
platform can call with its own IAM identity — into the ModelCatalog DynamoDB
table on deployment. Every other provider is operator-onboarded through the API
with a credential reference, so it has no place here.

Two providers are seeded:

* **bedrock** — plus an asynchronous invocation of the catalog sync Lambda, which
  discovers and populates every Bedrock foundation model. This solves a
  chicken-and-egg problem: the sync worker only processes providers that already
  exist, and nothing else creates the first record.
* **aws-transcribe** — provider *and* its single `batch` provider-model row.
  There is deliberately no sync worker for it: Amazon Transcribe has no model
  catalog to enumerate, it is one batch API, so the row is authored here. Without
  that row `POST /transcribe` 404s at model resolution — the resolver requires a
  concrete ProviderModel and has no synthetic-model path.

The `batch` row's modality pair is load-bearing rather than decorative:
`deriveCapabilities` reads audio-in + text-out as the `transcribe` capability
(which is what a capability-filtered model picker filters on), and
`inferenceTypesSupported: ["BATCH"]` is what sets `supportsAsyncJobs`.

Called by the CDK Provider framework — the Provider handles CloudFormation
response lifecycle. This handler returns a physical resource ID on success
or raises on failure.

"""

import json
import logging
from datetime import UTC, datetime

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
lambda_client = boto3.client("lambda")

#: Marks a row as owned by this seeder.
#:
#: Load-bearing, not informational. Rows are refreshed on every deploy so a fix
#: to their shape actually lands — a put-if-absent seed silently writes nothing on
#: re-run, which has already cost this project a debugging session. The refresh is
#: conditional on this marker, so a row an operator created or took over through
#: the API is never clobbered.
SEEDED_BY = "cdk-seed"


def _put_seed_owned(table, item: dict, description: str) -> bool:
    """Write a seed-owned row, refreshing it but never overwriting operator edits.

    Returns True when the row was written, False when it exists and is no longer
    seed-owned.
    """
    # The rate is owned by catalog sync (fetched from the AWS Price List), not by this
    # seeder. A full put on every deploy would wipe it until the next nightly sync and
    # price every job in between as unknown, so a stored rate is carried across.
    if "pricing" not in item:
        existing = table.get_item(Key={"PK": item["PK"], "SK": item["SK"]}).get("Item") or {}
        if existing.get("pricing") is not None:
            item = {**item, "pricing": existing["pricing"]}
    try:
        table.put_item(
            Item=item,
            ConditionExpression=("attribute_not_exists(PK) OR seededBy = :seeded_by"),
            ExpressionAttributeValues={":seeded_by": SEEDED_BY},
        )
        logger.info("Seeded %s", description)
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        # Someone took ownership through the API. Their record wins — reverting it
        # on every deploy would make an operator change look like it never applied.
        logger.info("Left %s alone: it is no longer seed-owned", description)
        return False


def _seed_bedrock_provider(table, tenant_id: str, region: str) -> bool:
    """Seed the default Bedrock provider if it doesn't already exist.

    Returns True if the provider was created, False if it already existed.

    Kept as put-if-absent (unlike the Transcribe rows below) because this record
    predates the seed-ownership marker: adding the marker retroactively would not
    match rows already in the table, and the return value gates the catalog sync
    trigger — refreshing the row on every deploy would re-trigger a full Bedrock
    catalog sync on every deploy with it.
    """
    now = datetime.now(UTC).isoformat()
    item = {
        "PK": f"TENANT#{tenant_id}",
        "SK": "PROVIDER#bedrock",
        "entityType": "Provider",
        "providerId": "bedrock",
        "tenantId": tenant_id,
        "displayName": "Amazon Bedrock",
        "type": "bedrock",
        "status": "active",
        "credentialRef": "",
        "config": {"region": region, "autoSyncModels": True},
        "healthBand": "healthy",
        "lastHealthCheck": None,
        "lastSyncedAt": None,
        "modelCount": 0,
        "autoPopulated": True,
        "createdBy": SEEDED_BY,
        "createdAt": now,
        "updatedAt": now,
        "version": 1,
    }
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
        logger.info("Seeded default Bedrock provider for tenant %s", tenant_id)
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        logger.info("Bedrock provider already exists for tenant %s", tenant_id)
        return False


def _seed_transcribe_provider(table, tenant_id: str, region: str, revision: str) -> None:
    """Seed the Amazon Transcribe provider and its single batch provider-model.

    `credentialRef` is empty and stays empty: Transcribe authenticates with the
    service's own IAM identity, which is why `usesAwsIamAuth()` exempts it from
    every credential gate. A non-empty value here would be a lie the API would
    then try to resolve against the Integration Service.
    """
    now = datetime.now(UTC).isoformat()

    _put_seed_owned(
        table,
        {
            "PK": f"TENANT#{tenant_id}",
            "SK": "PROVIDER#aws-transcribe",
            "entityType": "Provider",
            "providerId": "aws-transcribe",
            "tenantId": tenant_id,
            "displayName": "Amazon Transcribe",
            "type": "aws-transcribe",
            "status": "active",
            # IAM-authenticated: there is no credential to reference.
            "credentialRef": "",
            # No autoSyncModels: there is no catalog to enumerate, so the single
            # provider-model row below is authored rather than discovered.
            "config": {"region": region},
            "healthBand": "healthy",
            "lastHealthCheck": None,
            "lastSyncedAt": now,
            "modelCount": 1,
            "autoPopulated": True,
            "createdBy": SEEDED_BY,
            "seededBy": SEEDED_BY,
            "seedRevision": revision,
            "createdAt": now,
            "updatedAt": now,
            "version": 1,
        },
        f"Amazon Transcribe provider for tenant {tenant_id}",
    )

    _put_seed_owned(
        table,
        {
            "PK": f"TENANT#{tenant_id}",
            "SK": "PROVIDER_MODEL#aws-transcribe#batch",
            "providerId": "aws-transcribe",
            "tenantId": tenant_id,
            "providerModelId": "batch",
            "modelName": "Amazon Transcribe (batch)",
            "providerName": "Amazon",
            "region": region,
            # audio in + text out is what deriveCapabilities reads as the
            # `transcribe` capability — the one a capability-filtered picker
            # filters on. Classifying it by output alone would file it under
            # `chat` with every LLM and make it unfindable.
            "inputModalities": ["AUDIO"],
            "outputModalities": ["TEXT"],
            "responseStreamingSupported": False,
            # Matches /async|batch/i, which is what sets supportsAsyncJobs — the
            # flag that tells a caller this model cannot answer synchronously.
            "inferenceTypesSupported": ["BATCH"],
            "status": "active",
            "lastSyncedAt": now,
            # No `pricing` here: catalog sync fetches the per-audio-second rate from
            # the AWS Price List nightly (`infra/compute-pricing.ts`), and
            # `_put_seed_owned` carries a stored rate across this refresh.
            "seededBy": SEEDED_BY,
            "seedRevision": revision,
        },
        f"Amazon Transcribe batch model for tenant {tenant_id}",
    )


def _seed_internal_provider(table, tenant_id: str) -> bool:
    """Seed the ``internal`` provider that carries this deployment's own runtime models.

    Same chicken-and-egg as Bedrock, one step worse. ``catalog-sync`` publishes the
    installed runtime models on ``case 'internal'``, but that switch is only reached for
    a provider that ALREADY EXISTS in the table, and nothing created one. So every
    internal model would stay unpublished, because the loop that publishes them never ran.

    Distinct from Bedrock in two ways that matter:

    ``credentialRef`` is empty and no credential is resolved — ``case 'internal'`` in
    ``catalog-sync/index.ts`` says why: the inference functions live in this account and
    are invoked with the service's own role, so requiring a credential would make the
    platform's own models need an Integration Service entry to be discoverable.

    ``config`` carries no ``region``. ``ProviderConfig.region`` is optional and a region
    would be a claim about where an external endpoint lives; these models have no
    endpoint.

    Returns True if the provider was created, False if it already existed.
    """
    now = datetime.now(UTC).isoformat()
    item = {
        "PK": f"TENANT#{tenant_id}",
        "SK": "PROVIDER#internal",
        "entityType": "Provider",
        "providerId": "internal",
        "tenantId": tenant_id,
        "displayName": "Media Lake (internal)",
        "type": "internal",
        "status": "active",
        "credentialRef": "",
        "config": {"autoSyncModels": True},
        # `healthBand`, not `healthStatus`: the four canonical bands are the only
        # strings anything may emit for health, and `Provider.healthBand` is the field
        # the read path exposes.
        "healthBand": "healthy",
        "lastHealthCheck": None,
        "lastSyncedAt": None,
        "modelCount": 0,
        "autoPopulated": True,
        "createdBy": "cdk-seed",
        "createdAt": now,
        "updatedAt": now,
        "version": 1,
    }
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
        logger.info("Seeded internal ONNX provider for tenant %s", tenant_id)
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        logger.info("Internal provider already exists for tenant %s", tenant_id)
        return False


def _trigger_catalog_sync(function_name: str) -> None:
    """Invoke the catalog sync Lambda asynchronously to populate models."""
    logger.info("Triggering catalog sync Lambda: %s", function_name)
    lambda_client.invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=json.dumps(
            {
                "source": "cdk-seed",
                "detail-type": "Scheduled Event",
                "detail": {},
            }
        ),
    )
    logger.info("Catalog sync Lambda invoked asynchronously")


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    table_name = props.get("TableName", "")
    tenant_id = props.get("DefaultTenantId", "default")
    region = props.get("Region", "us-east-1")
    catalog_sync_fn = props.get("CatalogSyncFunctionName", "")
    seed_revision = str(props.get("SeedRevision", "1"))
    # ModelsService always sets it now: every internal model is a runtime model installed
    # after deploy. Kept as a property so a caller can still opt out.
    seed_internal = str(props.get("SeedInternalProvider", "false")).lower() == "true"

    physical_resource_id = f"seed-bedrock-provider-{tenant_id}"

    logger.info(
        "Handling %s for tenant %s on table %s (seed revision %s)",
        request_type,
        tenant_id,
        table_name,
        seed_revision,
    )

    if request_type in ("Create", "Update"):
        table = dynamodb.Table(table_name)
        created = _seed_bedrock_provider(table, tenant_id, region)
        _seed_transcribe_provider(table, tenant_id, region, seed_revision)
        if seed_internal:
            created = _seed_internal_provider(table, tenant_id) or created

        # Trigger catalog sync to populate models: always on Create, and on Update when a
        # provider was just created. Runtime models reach the catalog when their
        # Deployment changes status (the RuntimeModelStatusSyncRule, task 4.4), not at
        # deploy.
        if catalog_sync_fn and (request_type == "Create" or created):
            _trigger_catalog_sync(catalog_sync_fn)

    elif request_type == "Delete":
        logger.info("Delete request — seeded providers are retained")

    return {"PhysicalResourceId": physical_resource_id}

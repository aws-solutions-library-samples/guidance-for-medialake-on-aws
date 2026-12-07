"""CDK Custom Resource handler for the Node Catalog Seeder.

Routes CloudFormation CREATE/UPDATE/DELETE lifecycle events using the
CDK Provider framework protocol.  CREATE and UPDATE trigger seed_catalog()
to populate DynamoDB and OpenSearch.  DELETE is a no-op for safety.

This handler is invoked by ``aws_cdk.custom_resources.Provider`` as its
``on_event_handler``.  The Provider framework handles sending CloudFormation
responses — this function just returns a result dict.
"""

from aws_lambda_powertools import Logger
from logic import seed_catalog

logger = Logger()

PHYSICAL_RESOURCE_ID = "node-catalog-seeder"


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — CDK Provider *on_event_handler*.

    Args:
        event: CloudFormation custom resource event with ``RequestType``,
               ``ResourceProperties``, etc.
        context: Lambda context (unused).

    Returns:
        dict with ``PhysicalResourceId`` and ``Data`` for the Provider
        framework.
    """
    request_type = event.get("RequestType", "")
    logger.info("Catalog seeder invoked: RequestType=%s", request_type)

    if request_type == "Delete":
        logger.info("DELETE — no-op, node data retained for safety")
        return {"PhysicalResourceId": PHYSICAL_RESOURCE_ID}

    # CREATE or UPDATE — run the seeder
    props = event.get("ResourceProperties", {})
    definitions_dir = props.get("DefinitionsDir") or None

    result = seed_catalog(definitions_dir=definitions_dir)
    logger.info(
        "Seed catalog complete: created=%s updated=%s errors=%s",
        result["created"],
        result["updated"],
        result["errors"],
    )

    return {
        "PhysicalResourceId": PHYSICAL_RESOURCE_ID,
        "Data": result,
    }

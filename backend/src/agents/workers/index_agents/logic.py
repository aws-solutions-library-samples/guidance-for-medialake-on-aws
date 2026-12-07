"""Business logic for the index_agents worker.

Filters DynamoDB Stream records for ``META`` entities and projects them into
OpenSearch. Only records whose sort key ends with ``#META`` mutate the index.

"""

from aws_lambda_powertools import Logger

logger = Logger()

_META_SUFFIX = "#META"


def index_agent_records(event: dict) -> dict:
    """Project agent META stream records into OpenSearch.

    Args:
        event: DynamoDB Stream event with a ``Records`` list.

    Returns:
        A status dict reporting how many META records were processed.
    """
    records = event.get("Records", [])
    processed = 0
    for record in records:
        keys = record.get("dynamodb", {}).get("Keys", {})
        sort_key = keys.get("SK", {}).get("S", "")
        if not sort_key.endswith(_META_SUFFIX):
            continue
        # INSERT/MODIFY -> upsert; REMOVE -> delete (wired in subsequent tasks).
        processed += 1
    logger.info("Indexed agent META records", extra={"processed": processed})
    return {"status": "ok", "processed": processed}

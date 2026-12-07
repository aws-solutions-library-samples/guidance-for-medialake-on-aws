"""The relay's real side effects: EventBridge, the Activity index, the data table."""

from __future__ import annotations

from functools import cache

import boto3

from shared_utilities import entity_keys as ek
from shared_utilities.events import put_outbox_entries

try:
    import logic
except ModuleNotFoundError:
    from workers.activity_relay import logic


@cache
def _table():
    return boto3.resource("dynamodb").Table(ek.data_table_name())


def purged_partitions(rows: list[dict]) -> set[str]:
    """Partitions among *rows* whose entity is purging or no longer exists.

    One consistent ``BatchGetItem`` per 100 distinct partitions, reading ``CORE``'s
    ``status`` only. A row whose partition is not an entity partition is never reported.
    """
    from domain.events import PROJECTION_GONE, projection_state

    table = _table()
    pks = sorted({str(r["PK"]) for r in rows if ek.entity_id_from_pk(str(r.get("PK", "")))})
    live: dict[str, dict] = {}
    for start in range(0, len(pks), 100):
        request: dict = {
            table.name: {
                "Keys": [{"PK": pk, "SK": ek.CORE} for pk in pks[start : start + 100]],
                "ConsistentRead": True,
                "ProjectionExpression": "PK, #s",
                "ExpressionAttributeNames": {"#s": "status"},
            }
        }
        while request:
            response = table.meta.client.batch_get_item(RequestItems=request)
            for item in response.get("Responses", {}).get(table.name, []):
                live[str(item["PK"])] = item
            request = response.get("UnprocessedKeys") or {}
    return {pk for pk in pks if projection_state(live.get(pk)) == PROJECTION_GONE}


def default_sinks() -> logic.Sinks:
    from infra.activity_index import index_documents

    return logic.Sinks(
        publish=put_outbox_entries,
        index=index_documents,
        table=_table(),
        purged=purged_partitions,
    )

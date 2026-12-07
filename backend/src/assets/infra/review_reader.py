"""Read-only view of the Reviews table, for the segment plane's review hold.

A lane held for review may only move ``production`` to the version the review pinned, and
only once that review is approved. The Assets service needs two facts about a review to
enforce that: its status, and which version of a namespace its subjects pin
(``subject.metadata.versions[namespace]``). It reads them straight from the Reviews table,
the same cross-domain read pattern the Reviews service uses for asset owner facts.

The read is deliberately narrow — the review ``METADATA`` item and its ``SUBJECT#`` rows —
and never writes. Keys mirror ``backend/src/reviews/infra/keys.py``.
"""

from __future__ import annotations

import os
from typing import Any

from domain.review_hold import ReviewPin

__all__ = ["ReviewReader"]

REVIEWS_TABLE_ENV = "REVIEWS_TABLE_NAME"


class ReviewReader:
    def __init__(self, table_name: str | None = None, dynamodb_resource: Any = None) -> None:
        self._table_name = (
            table_name if table_name is not None else os.environ.get(REVIEWS_TABLE_ENV, "")
        )
        self._dynamodb = dynamodb_resource
        self._table = None

    @property
    def configured(self) -> bool:
        return bool(self._table_name)

    @property
    def table(self) -> Any:
        if self._table is None:
            import boto3

            resource = self._dynamodb or boto3.resource("dynamodb")
            self._table = resource.Table(self._table_name)
        return self._table

    def get(self, tenant_id: str, review_id: str) -> ReviewPin | None:
        """The review's status and pins, or ``None`` when it does not exist in the tenant."""
        if not review_id or "#" in review_id or "#" in tenant_id:
            return None
        pk = f"TENANT#{tenant_id}#REVIEW#{review_id}"
        item = self.table.get_item(Key={"PK": pk, "SK": "METADATA"}).get("Item")
        if not item:
            return None
        asset_ids = tuple(
            str(a.get("asset_id") or a.get("assetId") or "")
            for a in (item.get("assets") or [])
            if isinstance(a, dict)
        )
        versions: dict[str, int] = {}
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :s)",
            "ExpressionAttributeValues": {":pk": pk, ":s": "SUBJECT#"},
        }
        while True:
            page = self.table.query(**kwargs)
            for row in page.get("Items") or []:
                pins = ((row.get("subject") or {}).get("metadata") or {}).get("versions") or {}
                for namespace, version in pins.items():
                    try:
                        versions[str(namespace)] = int(version)
                    except (TypeError, ValueError):
                        continue
                if row.get("asset_id"):
                    asset_ids = (*asset_ids, str(row["asset_id"]))
            if not page.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return ReviewPin(
            review_id=review_id,
            status=str(item.get("status") or ""),
            asset_ids=tuple(dict.fromkeys(a for a in asset_ids if a)),
            versions=versions,
        )

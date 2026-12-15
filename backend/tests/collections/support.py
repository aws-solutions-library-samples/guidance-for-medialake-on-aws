"""Constants and table helpers shared by the Collections repository tests."""

from __future__ import annotations

TABLE_NAME = "test-collections"
TENANT = "tenant-1"

#: index name -> (partition key attribute, sort key attribute, projection). The names are the
#: ones in ``CollectionsService.GSI_KEYS`` and the CDK table.
INDEXES = {
    "by-parent": ("parentKey", "nameKey", "ALL"),
    "by-owner": ("ownerKey", "collectionKey", "KEYS_ONLY"),
    "by-grantee": ("granteeKey", "collectionKey", "KEYS_ONLY"),
    "by-ref": ("refLookupKey", "collectionKey", "KEYS_ONLY"),
}


def create_collections_table(dynamodb) -> None:
    """Create the table as the CDK stack does: ``PK``/``SK`` and the four indexes."""
    attributes = {"PK", "SK"} | {a for pk, sk, _ in INDEXES.values() for a in (pk, sk)}
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": a, "AttributeType": "S"} for a in sorted(attributes)
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": name,
                "KeySchema": [
                    {"AttributeName": pk, "KeyType": "HASH"},
                    {"AttributeName": sk, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": projection},
            }
            for name, (pk, sk, projection) in INDEXES.items()
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class Clock:
    """A strictly increasing fake clock, so timestamps order the way writes do."""

    def __init__(self) -> None:
        self.ticks = 0

    def __call__(self) -> str:
        self.ticks += 1
        return f"2026-01-01T00:00:00.{self.ticks:06d}Z"

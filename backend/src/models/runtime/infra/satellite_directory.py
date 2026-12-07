"""Read ``PLATFORM`` satellite records from the config table.

The runtime never writes a satellite record except through the attach transaction
(``RuntimeTable.attach_location``); this reads them, so a location's account and region come from
the satellite and nowhere else. Only the ``TENANT#PLATFORM`` partition is read.
"""

from __future__ import annotations

from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

__all__ = ["SatelliteDirectory"]

_DESER = TypeDeserializer()
_SER = TypeSerializer()
PLATFORM_PK = "TENANT#PLATFORM"


class SatelliteDirectory:
    def __init__(self, table_name: str, client: Any = None) -> None:
        self.table_name = table_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = boto3.client("dynamodb")
        return self._client

    def get(self, satellite_id: str) -> dict[str, Any] | None:
        """The ``PLATFORM`` satellite with this id (with ``PK``/``SK``), or ``None``."""
        kwargs: dict[str, Any] = {
            "TableName": self.table_name,
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "FilterExpression": "satellite_id = :id",
            "ExpressionAttributeValues": {
                ":pk": {"S": PLATFORM_PK},
                ":sk": {"S": "SATELLITE#"},
                ":id": {"S": satellite_id},
            },
        }
        while True:
            page = self.client.query(**kwargs)
            for raw in page.get("Items", []):
                return {k: _DESER.deserialize(v) for k, v in raw.items()}
            if not page.get("LastEvaluatedKey"):
                return None
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def update_extension(
        self, satellite_key: dict[str, str], location_id: str, fields: dict[str, Any]
    ) -> None:
        """Set ``model_runtime.<field>`` values, only while the extension names this location.

        The foundation's outputs, the pinned fingerprints and the like. A satellite
        whose extension was cleared or reattached since it was read is left alone.
        """
        if not fields:
            return
        names = {f"#f{i}": k for i, k in enumerate(fields)}
        values = {f":v{i}": _SER.serialize(v) for i, v in enumerate(fields.values())}
        values[":id"] = _SER.serialize(location_id)
        self.client.update_item(
            TableName=self.table_name,
            Key={k: _SER.serialize(v) for k, v in satellite_key.items()},
            UpdateExpression="SET "
            + ", ".join(f"model_runtime.{n} = :v{i}" for i, n in enumerate(names)),
            ConditionExpression="model_runtime.location_id = :id",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

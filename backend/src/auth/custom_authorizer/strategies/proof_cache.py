"""Verified caller proofs shared across authorizer containers.

Each container caches the proofs it verified in memory, but a caller's calls land
on many containers, so most of them would ask STS again. Rows in the auth table
let the first container's answer serve the others:

    PK = "PROOF#{sha256 of the proof}"   SK = "PROOF"
    account, role_name, arn, expires_at, ttl

Only a hash of the proof is stored, never the proof. A row expires with its
proof (DynamoDB TTL removes it later; the reader checks ``expires_at`` itself).
Only the authorizer writes these rows, and a fault reading them is a cache miss.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from shared_utilities.caller_proof import ProvenCaller

_HASH = re.compile(r"^[0-9a-f]{64}$")


class DynamoProofCache:
    def __init__(self, table: Any) -> None:
        self._table = table

    @staticmethod
    def _key(key: str) -> dict[str, str] | None:
        return {"PK": f"PROOF#{key}", "SK": "PROOF"} if _HASH.match(key or "") else None

    def get(self, key: str) -> tuple[float, ProvenCaller] | None:
        k = self._key(key)
        if k is None:
            return None
        item = self._table.get_item(Key=k).get("Item")
        if not item:
            return None
        return float(item["expires_at"]), ProvenCaller(
            account=str(item["account"]), role_name=str(item["role_name"]), arn=str(item["arn"])
        )

    def put(self, key: str, expires_at: float, caller: ProvenCaller) -> None:
        k = self._key(key)
        if k is None:
            return
        self._table.put_item(
            Item={
                **k,
                "account": caller.account,
                "role_name": caller.role_name,
                "arn": caller.arn,
                "expires_at": Decimal(str(expires_at)),
                "ttl": int(expires_at) + 60,
            }
        )


class DynamoRoleTagCache:
    """A role's IAM tags in the auth table, shared across authorizer containers.

    ``PK = "ROLETAGS#{role}"``, ``SK = "ROLETAGS"``, valid for 300 s. A full sync
    scales the authorizer out, and without this every new container asked IAM for
    the same roles' tags at once (service-caller-proof design, section 9).
    """

    TTL_SECONDS = 300

    def __init__(self, table: Any, clock=None) -> None:
        import time

        self._table = table
        self._clock = clock or time.time

    @staticmethod
    def _key(role: str) -> dict[str, str]:
        return {"PK": f"ROLETAGS#{role}", "SK": "ROLETAGS"}

    def get(self, role: str) -> dict[str, str] | None:
        item = self._table.get_item(Key=self._key(role)).get("Item")
        if not item or float(item.get("expires_at") or 0) <= self._clock():
            return None
        return {str(k): str(v) for k, v in (item.get("tags") or {}).items()}

    def put(self, role: str, tags: dict[str, str]) -> None:
        expires = self._clock() + self.TTL_SECONDS
        self._table.put_item(
            Item={
                **self._key(role),
                "tags": dict(tags),
                "expires_at": Decimal(str(expires)),
                "ttl": int(expires) + 60,
            }
        )

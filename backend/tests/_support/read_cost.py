"""A read/write cost meter over a boto3 DynamoDB ``Table``'s client (moto-backed).

Counts, per operation, the ITEMS a call read or wrote and an approximation of the
capacity DynamoDB would bill for them, so a test can assert that an operation's cost
does not grow with a collection's size (live-source-read-efficiency R4/R5/R7).

Hooked on ``Table.meta.client``: the repositories read through the boto3 resource
``Table``, whose methods delegate to that client, so wrapping it sees every
``query`` / ``get_item`` / ``batch_get_item`` / ``scan`` and every write.

Capacity is approximated the way DynamoDB rounds it — reads per 4 KB of item data
(``Count`` × average size is not available, so each returned item is sized from its
JSON form), halved for eventually consistent reads; writes per 1 KB per item, doubled
inside a transaction. ``ScannedCount`` is what a Query actually touched, including items
a FilterExpression dropped, and is the number that grows when a read hides growth.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


def _size(item: Any) -> int:
    return len(json.dumps(item, default=_default))


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, set | frozenset):
        return sorted(value)
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


@dataclass
class ReadCost:
    """What the metered client did between two ``snapshot()`` calls."""

    calls: dict[str, int] = field(default_factory=dict)
    items_read: int = 0
    items_scanned: int = 0
    items_written: int = 0
    rcu: float = 0.0
    wcu: float = 0.0

    def add_call(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def __sub__(self, other: ReadCost) -> ReadCost:
        return ReadCost(
            calls={k: v - other.calls.get(k, 0) for k, v in self.calls.items()},
            items_read=self.items_read - other.items_read,
            items_scanned=self.items_scanned - other.items_scanned,
            items_written=self.items_written - other.items_written,
            rcu=self.rcu - other.rcu,
            wcu=self.wcu - other.wcu,
        )

    def copy(self) -> ReadCost:
        return ReadCost(
            dict(self.calls),
            self.items_read,
            self.items_scanned,
            self.items_written,
            self.rcu,
            self.wcu,
        )


class ReadCostMeter:
    """Wraps the client behind a boto3 ``Table`` and keeps a running :class:`ReadCost`."""

    _READS = ("query", "scan", "get_item", "batch_get_item")
    _WRITES = ("put_item", "update_item", "delete_item", "batch_write_item", "transact_write_items")

    def __init__(self, table) -> None:
        self._client = table.meta.client
        self._originals: dict[str, Any] = {}
        self.total = ReadCost()
        for name in self._READS + self._WRITES:
            original = getattr(self._client, name)
            self._originals[name] = original
            setattr(self._client, name, self._wrap(name, original))

    def close(self) -> None:
        for name, original in self._originals.items():
            setattr(self._client, name, original)

    def snapshot(self) -> ReadCost:
        return self.total.copy()

    def _wrap(self, name: str, original):
        def counted(*args, **kwargs):
            response = original(*args, **kwargs)
            self.total.add_call(name)
            self._account(name, kwargs, response)
            return response

        return counted

    def _account(self, name: str, kwargs: dict, response: dict) -> None:
        consistent = bool(kwargs.get("ConsistentRead"))
        factor = 1.0 if consistent else 0.5
        if name in ("query", "scan"):
            items = response.get("Items") or []
            self.total.items_read += len(items)
            self.total.items_scanned += int(response.get("ScannedCount") or len(items))
            size = sum(_size(i) for i in items)
            self.total.rcu += max(1.0, math.ceil(size / 4096)) * factor
        elif name == "get_item":
            item = response.get("Item")
            if item is not None:
                self.total.items_read += 1
                self.total.items_scanned += 1
            self.total.rcu += math.ceil((_size(item) if item else 1) / 4096) * factor
        elif name == "batch_get_item":
            for items in (response.get("Responses") or {}).values():
                self.total.items_read += len(items)
                self.total.items_scanned += len(items)
                self.total.rcu += sum(math.ceil(_size(i) / 4096) for i in items) * factor
        elif name in ("put_item", "update_item", "delete_item"):
            self.total.items_written += 1
            payload = kwargs.get("Item") or kwargs.get("ExpressionAttributeValues") or {}
            self.total.wcu += max(1, math.ceil(_size(payload) / 1024))
        elif name == "batch_write_item":
            for reqs in (kwargs.get("RequestItems") or {}).values():
                self.total.items_written += len(reqs)
                for req in reqs:
                    body = (
                        (req.get("PutRequest") or {}).get("Item")
                        or (req.get("DeleteRequest") or {}).get("Key")
                        or {}
                    )
                    self.total.wcu += max(1, math.ceil(_size(body) / 1024))
        elif name == "transact_write_items":
            items = kwargs.get("TransactItems") or []
            self.total.items_written += len(items)
            for entry in items:
                body = next(iter(entry.values()), {})
                payload = (
                    body.get("Item")
                    or body.get("ExpressionAttributeValues")
                    or body.get("Key")
                    or {}
                )
                self.total.wcu += 2 * max(1, math.ceil(_size(payload) / 1024))

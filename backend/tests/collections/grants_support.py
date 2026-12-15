"""Builders and fakes for the grants, ownership and picker tests."""

from __future__ import annotations

import json
from typing import Any

from boto3.dynamodb.types import TypeSerializer
from domain.access import Caller
from domain.grants_service import GrantsService

from .service_support import NOW, FakeDepth, FakeScheduler, FakeSearcher, build_service
from .support import TENANT

_SERIALIZER = TypeSerializer()


def build_grants(repo, *, tenant_wide_allowed: bool = True, directory=None):
    """``(CollectionService, GrantsService)`` over ``repo`` at the fixed test time."""
    collections = build_service(
        repo,
        FakeSearcher(),
        FakeDepth(),
        FakeScheduler(),
        tenant_wide_allowed=tenant_wide_allowed,
    )
    return collections, GrantsService(
        collections, tenant_id=TENANT, directory=directory, clock=lambda: NOW
    )


def person(user_id: str, *, admin: bool = False, roles: dict[str, str] | None = None) -> Caller:
    return Caller(user_id, TENANT, admin, dict(roles or {}))


class FakeDirectory:
    def __init__(self, users=None, teams=None, *, users_truncated=False, strict=False) -> None:
        #: ``strict``: the lists are the whole tenant, so an id outside them is "not found".
        self._strict = strict
        self._users = users or []
        self._teams = teams or []
        self._users_truncated = users_truncated
        self.calls: list[str] = []
        #: Membership checks made by grants, kept apart from the picker's list reads.
        self.lookups: list[str] = []

    def users(self, tenant_id):
        self.calls.append("users")
        return list(self._users), self._users_truncated

    def teams(self, tenant_id):
        self.calls.append("teams")
        return list(self._teams), False

    def has_user(self, tenant_id, user_id):
        self.lookups.append("has_user")
        if not self._strict:
            return None
        return any(u["id"] == user_id for u in self._users)

    def has_team(self, tenant_id, team_id):
        self.lookups.append("has_team")
        if not self._strict:
            return None
        return any(t["id"] == team_id for t in self._teams)


def stream_record(old_row: dict[str, Any] | None, new_row: dict[str, Any]) -> dict[str, Any]:
    """A stream record from two raw table rows (what the relay reads after a repository write)."""

    def plain(row: dict[str, Any]) -> dict[str, Any]:
        def default(value):
            return int(value) if value == int(value) else float(value)

        return json.loads(json.dumps(row, default=default))

    def image(row: dict[str, Any]) -> dict[str, Any]:
        return {k: _SERIALIZER.serialize(v) for k, v in plain(row).items()}

    body: dict[str, Any] = {
        "Keys": {"PK": {"S": new_row["PK"]}, "SK": {"S": new_row["SK"]}},
        "SequenceNumber": "000000000000000000001",
        "ApproximateCreationDateTime": 1_780_000_000.0,
        "NewImage": image(new_row),
    }
    if old_row is not None:
        body["OldImage"] = image(old_row)
    return {"eventName": "MODIFY" if old_row else "INSERT", "dynamodb": body}


def raw_core(repo, collection_id: str) -> dict[str, Any]:
    return repo._table.get_item(Key=repo._core_key(collection_id), ConsistentRead=True)["Item"]

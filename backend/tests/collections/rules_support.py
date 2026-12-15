"""Fixtures for the rule service, consumer and route tests: fakes of Search and the job queue."""

from __future__ import annotations

from typing import Any

from domain.item_access import ItemAccess
from domain.models import GrantLevel, Rule
from domain.rules_consumer import SavedMatchConsumer
from domain.rules_service import Registration, RulesService, SearchCallError, owner_ref
from infra.aux_repositories import RuleRepository

from .items_support import CONTRIBUTOR, OWNER, VIEWER, World, caller
from .support import TABLE_NAME, TENANT

C = "c1"
DOC = {
    "schemaVersion": 1,
    "target": "asset",
    "match": {"field": "media_type", "op": "in", "value": ["video"]},
}
DOC2 = {**DOC, "match": {"field": "media_type", "op": "in", "value": ["audio"]}}
ENTITY_DOC = {
    "schemaVersion": 1,
    "target": "entity",
    "match": {"field": "entity_type_id", "op": "in", "value": ["person"]},
}


class FakeSearch:
    """Search's saved-match routes. Failures are queued per method with :meth:`fail`."""

    def __init__(self) -> None:
        self.registered: dict[str, tuple[int, dict[str, Any]]] = {}
        self.calls: list[tuple[str, str]] = []
        self._failures: dict[str, list[SearchCallError]] = {}
        self._backfills = 0
        self.preview_count = 12

    def fail(self, method: str, error: SearchCallError) -> None:
        self._failures.setdefault(method, []).append(error)

    def _maybe_fail(self, method: str) -> None:
        queued = self._failures.get(method)
        if queued:
            raise queued.pop(0)

    def _next_backfill(self) -> str:
        self._backfills += 1
        return f"bf{self._backfills}"

    def register(self, ref: str, version: int, rule: dict[str, Any]) -> Registration:
        self.calls.append(("register", ref))
        self._maybe_fail("register")
        self.registered[ref] = (version, rule)
        return Registration(f"sm_{ref}", self._next_backfill(), version)

    def deregister(self, ref: str) -> None:
        self.calls.append(("deregister", ref))
        self._maybe_fail("deregister")
        self.registered.pop(ref, None)

    def backfill(self, ref: str) -> Registration:
        self.calls.append(("backfill", ref))
        self._maybe_fail("backfill")
        if ref not in self.registered:
            raise SearchCallError(404, "NOT_FOUND", "No saved match is registered")
        return Registration(f"sm_{ref}", self._next_backfill(), self.registered[ref][0])

    def preview(self, rule: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("preview", ""))
        self._maybe_fail("preview")
        return {"target": rule.get("target"), "count": self.preview_count}


class FakeQueue:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, str, int]] = []

    def send(self, tenant_id, collection_id, rule_id, job, *, delay=0) -> None:
        self.sent.append((tenant_id, collection_id, rule_id, job, delay))


class Counter:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    def count(self, name: str, value: int = 1) -> None:
        self.values[name] = self.values.get(name, 0) + value

    def __getitem__(self, name: str) -> int:
        return self.values.get(name, 0)


class RulesWorld(World):
    """The item world plus rule rows, the service over a fake Search, and a consumer factory."""

    def __init__(self, dynamodb, clock) -> None:
        super().__init__(dynamodb, clock)
        self.rule_rows = RuleRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.search = FakeSearch()
        self.queue = FakeQueue()
        self.metrics = Counter()
        self._ids = 0
        self.create(C, grants={CONTRIBUTOR: GrantLevel.CONTRIBUTOR, VIEWER: GrantLevel.VIEWER})
        self.rules = RulesService(
            self.rule_rows,
            ItemAccess(self.reader),
            self.search,
            self.queue,
            tenant_id=TENANT,
            new_id=self._new_id,
        )

    def _new_id(self) -> str:
        self._ids += 1
        return f"r{self._ids}"

    def consumer(self, **kwargs: Any) -> SavedMatchConsumer:
        kwargs.setdefault("metrics", self.metrics)
        kwargs.setdefault("order_key", lambda: "a0V")
        return SavedMatchConsumer(TENANT, self.rule_rows, self.items, self.queue, **kwargs)

    def new_rule(self, document: dict[str, Any] = DOC) -> Rule:
        return self.rules.create_rule(caller(OWNER), C, name="Videos", document=document)

    def ref(self, rule_id: str) -> str:
        return owner_ref(C, rule_id)


def hit(rule_id: str, doc_id: str, *, version=1, seq=1, kind="asset", backfill=None, collection=C):
    detail = {
        "tenant_id": TENANT,
        "owner_ref": owner_ref(collection, rule_id),
        "saved_match_id": "sm",
        "savedMatchVersion": version,
        "document_kind": kind,
        "document_id": doc_id,
        "docSeq": seq,
    }
    if backfill:
        detail["backfillId"] = backfill
    return "SavedMatchHit", detail


def miss(rule_id: str, doc_id: str, *, version=1, seq=1, kind="asset", collection=C):
    _, detail = hit(rule_id, doc_id, version=version, seq=seq, kind=kind, collection=collection)
    return "SavedMatchMiss", detail


def failed(
    rule_id: str, *, version=1, reason="FIELD_REMOVED", fields=("media_type",), collection=C
):
    return "SavedMatchFailed", {
        "tenant_id": TENANT,
        "owner_ref": owner_ref(collection, rule_id),
        "saved_match_id": "sm",
        "savedMatchVersion": version,
        "reason": reason,
        "failedFields": list(fields),
    }


def completed(rule_id: str, backfill_id: str, *, version=1, hits=0, collection=C):
    return "SavedMatchBackfillCompleted", {
        "tenant_id": TENANT,
        "owner_ref": owner_ref(collection, rule_id),
        "saved_match_id": "sm",
        "backfillId": backfill_id,
        "savedMatchVersion": version,
        "hitCount": hits,
    }

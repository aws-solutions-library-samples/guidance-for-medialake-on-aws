"""The saved-match consumer: what Search reports about a rule becomes item inclusions.

Search emits ``SavedMatchHit``, ``SavedMatchMiss`` and ``SavedMatchBackfillCompleted`` for
``collection:{collectionId}:rule:{ruleId}``. This module applies them (design: Rules, Items):

* **Hit** sets ``rule:{id}`` on the item (creating the row), with ``seq = docSeq``: last writer
  wins, never clears ``excluded``. **Miss** drops it if ``docSeq`` is not older than the stored one.
  An event is ignored when its ``savedMatchVersion`` is older than the rule row's ``rule_version``,
  when the rule no longer exists, or when it is being deleted. Duplicates and reordering are
  harmless: every write is a conditional transition of one row.
* **BackfillCompleted** counts only when its version equals the rule's and its ``backfillId`` is the
  one the row waits for. The rule becomes ``ready`` and the **sweep** removes every ``rule:{id}``
  written for an older rule version: what the new backfill did not re-confirm is gone, and a partial
  read can never remove an item. The sweep pages the collection's item rows, saves a checkpoint on
  the rule row after every page and, when time runs out, queues itself again: it resumes where it
  was. A newer rule version makes the checkpoint stale (the newer completion sweeps for it).
* **Failed** (Search: the stored rule no longer validates, typically because a field it tests left
  the rule field catalog) moves the rule to ``failed`` with the reason and the field ids. Once a
  rule is failed this way its hits, misses and completions are ignored (it adds no items and a
  late backfill completion cannot make it ``ready``); editing the rule clears the failure.
* **Delete job** releases the items of a ``deleting`` rule (``keep``: they become manual;
  ``remove``: they go unless something else includes them), checkpointed the same way, and
  deletes the rule row at the end.

A completion that arrives while the registration that started it is still being saved
(``pending``) is retried (:class:`RetryLater`), not dropped.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain import order_keys
from domain.errors import VersionConflictError
from domain.models import (
    ItemKind,
    ItemRef,
    ItemWriteResult,
    Page,
    Rule,
    RuleState,
    get_current_timestamp,
    rule_inclusion_id,
)
from domain.rules_service import KEEP, JobQueue, owner_ref

from shared_utilities.refs import parse_ref, ref_key

logger = Logger(child=True)

#: The actor recorded on rows the consumer writes.
SYSTEM_ACTOR = "system:saved-match"

HIT = "SavedMatchHit"
MISS = "SavedMatchMiss"
BACKFILL_COMPLETED = "SavedMatchBackfillCompleted"
FAILED = "SavedMatchFailed"
#: A job the consumer queues for itself (sweep and delete continue from the rule row).
RULE_JOB = "CollectionRuleJob"
JOB_SWEEP = "sweep"
JOB_DELETE = "delete"

#: Item rows read per page of a sweep or delete job.
PAGE_SIZE = 100

#: Metric names.
RULE_HITS = "RuleHits"
RULE_MISSES = "RuleMisses"
BACKFILLS_COMPLETED = "BackfillsCompleted"
SWEEP_REMOVED = "SweepRemoved"
RULE_DRIFT_COUNT = "RuleDriftCount"
RULES_DELETED = "RulesDeleted"
EVENTS_IGNORED = "RuleEventsIgnored"
RULES_FAILED = "RulesFailed"


class InvalidEvent(ValueError):
    """The event cannot be applied however often it is retried. It is reported failed (and so
    dead-lettered) instead of being dropped."""


class RetryLater(Exception):
    """The event cannot be applied yet (its registration is still being saved). Retry it."""


class RuleItems(Protocol):
    """The part of ``infra.item_repository.ItemRepository`` the consumer uses."""

    def list(self, collection_id: str, *, limit: int = 100, token: str | None = None) -> Page: ...

    def rule_hit(
        self,
        collection_id: str,
        ref: ItemRef,
        *,
        rule_id: str,
        rule_version: int,
        seq: int,
        order_key: str,
        actor: str,
    ) -> ItemWriteResult: ...

    def rule_miss(
        self, collection_id: str, ref_key: str, *, rule_id: str, seq: int, actor: str
    ) -> ItemWriteResult: ...

    def rule_sweep(
        self,
        collection_id: str,
        ref_key: str,
        *,
        rule_id: str,
        below_rule_version: int,
        actor: str,
    ) -> ItemWriteResult: ...

    def rule_release(
        self, collection_id: str, ref_key: str, *, rule_id: str, keep: bool, actor: str
    ) -> ItemWriteResult: ...


class RuleRows(Protocol):
    """The part of ``infra.aux_repositories.RuleRepository`` the consumer uses."""

    def get(self, collection_id: str, rule_id: str) -> Rule | None: ...

    def set_state(
        self, collection_id: str, rule_id: str, state: RuleState, **kwargs: Any
    ) -> Rule: ...

    def save_progress(self, collection_id: str, rule_id: str, **kwargs: Any) -> Rule: ...

    def delete(
        self, collection_id: str, rule_id: str, *, expected_rule_version: int | None = None
    ) -> bool: ...


class Metrics(Protocol):
    def count(self, name: str, value: int = 1) -> None: ...


class NoMetrics:
    def count(self, name: str, value: int = 1) -> None:
        del name, value


@dataclass(frozen=True)
class OwnerRef:
    collection_id: str
    rule_id: str


def parse_owner_ref(value: object) -> OwnerRef:
    """``collection:{collectionId}:rule:{ruleId}``. Raises :class:`InvalidEvent`."""
    parts = value.split(":") if isinstance(value, str) else []
    if len(parts) != 4 or parts[0] != "collection" or parts[2] != "rule" or not all(parts):
        raise InvalidEvent(f"not a collection rule ownerRef: {value!r}")
    return OwnerRef(collection_id=parts[1], rule_id=parts[3])


def item_ref(kind: object, document_id: object) -> ItemRef:
    """The item a matched document stands for: an asset or an entity. Raises :class:`InvalidEvent`."""
    if not isinstance(document_id, str) or not document_id:
        raise InvalidEvent("document_id must be a non-empty string")
    if kind == "asset":
        raw = {"kind": "asset", "assetId": document_id}
    elif kind == "entity":
        raw = {"kind": "entity", "entityId": document_id}
    else:
        raise InvalidEvent(f"rules match assets and entities, not {kind!r}")
    try:
        parsed = parse_ref(raw)
    except ValueError as error:
        raise InvalidEvent(str(error)) from error
    return ItemRef(
        kind=ItemKind(parsed.kind),
        ref_key=ref_key(parsed),
        ref=parsed.model_dump(mode="json", by_alias=True, exclude_none=True),
    )


def _int(detail: dict[str, Any], name: str, *, minimum: int = 0) -> int:
    value = detail.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InvalidEvent(f"{name} must be an integer of at least {minimum}")
    return value


def _text(detail: dict[str, Any], name: str) -> str:
    value = detail.get(name)
    if not isinstance(value, str) or not value:
        raise InvalidEvent(f"{name} must be a non-empty string")
    return value


class SavedMatchConsumer:
    """Applies the saved-match events of ONE tenant. ``rules`` and ``items`` are bound to it."""

    def __init__(
        self,
        tenant_id: str,
        rules: RuleRows,
        items: RuleItems,
        queue: JobQueue,
        *,
        metrics: Metrics | None = None,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        page_size: int = PAGE_SIZE,
        order_key: Callable[[], str] | None = None,
        size_watch: Any = None,
    ) -> None:
        self._size_watch = size_watch
        self.tenant_id = tenant_id
        self._rules = rules
        self._items = items
        self._queue = queue
        self._metrics = metrics or NoMetrics()
        self._deadline = deadline
        self._clock = clock
        self._page_size = page_size
        self._order_key = order_key or _new_order_key
        self._cache: dict[tuple[str, str], Rule | None] = {}

    # --- entry ---

    def handle(self, detail_type: str, detail: dict[str, Any]) -> None:
        """Apply one event. Raises :class:`InvalidEvent` or :class:`RetryLater`, or any storage error."""
        if detail_type == HIT:
            self._hit(detail)
        elif detail_type == MISS:
            self._miss(detail)
        elif detail_type == BACKFILL_COMPLETED:
            self._completed(detail)
        elif detail_type == FAILED:
            self._failed(detail)
        elif detail_type == RULE_JOB:
            self._job(detail)
        else:
            raise InvalidEvent(f"unexpected event {detail_type!r}")

    # --- helpers ---

    def _rule(self, owner: OwnerRef, *, fresh: bool = False) -> Rule | None:
        key = (owner.collection_id, owner.rule_id)
        if fresh or key not in self._cache:
            self._cache[key] = self._rules.get(owner.collection_id, owner.rule_id)
        return self._cache[key]

    def _live_rule(self, owner: OwnerRef, version: int) -> Rule | None:
        """The rule an event of ``version`` may change, or ``None`` when it must be ignored."""
        rule = self._rule(owner)
        if (
            rule is None
            or rule.state == RuleState.DELETING
            or version < rule.rule_version
            or _search_failed(rule)
        ):
            self._metrics.count(EVENTS_IGNORED)
            return None
        return rule

    def _out_of_time(self) -> bool:
        return self._deadline is not None and self._clock() >= self._deadline

    # --- hit and miss ---

    def _hit(self, detail: dict[str, Any]) -> None:
        owner = parse_owner_ref(detail.get("owner_ref"))
        version = _int(detail, "savedMatchVersion", minimum=1)
        seq = _int(detail, "docSeq")
        ref = item_ref(detail.get("document_kind"), detail.get("document_id"))
        rule = self._live_rule(owner, version)
        if rule is None:
            return
        self._items.rule_hit(
            owner.collection_id,
            ref,
            rule_id=owner.rule_id,
            rule_version=version,
            seq=seq,
            order_key=self._order_key(),
            actor=SYSTEM_ACTOR,
        )
        self._metrics.count(RULE_HITS)
        if self._size_watch is not None:
            # A rule can pour a whole tenant into one collection: tell someone past 100000.
            self._size_watch.observe(self.tenant_id, owner.collection_id)

    def _miss(self, detail: dict[str, Any]) -> None:
        owner = parse_owner_ref(detail.get("owner_ref"))
        version = _int(detail, "savedMatchVersion", minimum=1)
        seq = _int(detail, "docSeq")
        ref = item_ref(detail.get("document_kind"), detail.get("document_id"))
        if self._live_rule(owner, version) is None:
            return
        self._items.rule_miss(
            owner.collection_id, ref.ref_key, rule_id=owner.rule_id, seq=seq, actor=SYSTEM_ACTOR
        )
        self._metrics.count(RULE_MISSES)

    # --- failure ---

    def _failed(self, detail: dict[str, Any]) -> None:
        """Search could not validate the stored rule: the rule is ``failed`` with its reason."""
        owner = parse_owner_ref(detail.get("owner_ref"))
        version = _int(detail, "savedMatchVersion", minimum=1)
        reason = _text(detail, "reason")
        fields = detail.get("failedFields") or []
        if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            raise InvalidEvent("failedFields must be a list of strings")
        rule = self._rule(owner, fresh=True)
        if rule is None or rule.state == RuleState.DELETING or version < rule.rule_version:
            self._metrics.count(EVENTS_IGNORED)
            return
        if rule.state == RuleState.FAILED and rule.failure_reason == reason:
            return  # delivered twice
        try:
            rule = self._rules.set_state(
                owner.collection_id,
                owner.rule_id,
                RuleState.FAILED,
                expected_rule_version=rule.rule_version,
                updated_by=SYSTEM_ACTOR,
                not_states=(RuleState.DELETING,),
                error=None,
                failure_reason=reason,
                failed_fields=sorted(fields),
                checkpoint=None,
            )
        except VersionConflictError:
            self._metrics.count(EVENTS_IGNORED)  # the rule changed under us
            return
        self._cache[(owner.collection_id, owner.rule_id)] = rule
        self._metrics.count(RULES_FAILED)
        logger.info(
            "Rule failed",
            extra={"rule_id": owner.rule_id, "reason": reason, "fields": sorted(fields)},
        )

    # --- completion and sweep ---

    def _completed(self, detail: dict[str, Any]) -> None:
        owner = parse_owner_ref(detail.get("owner_ref"))
        version = _int(detail, "savedMatchVersion", minimum=1)
        backfill_id = _text(detail, "backfillId")
        hit_count = _int(detail, "hitCount")
        rule = self._rule(owner, fresh=True)
        if (
            rule is None
            or rule.state == RuleState.DELETING
            or version < rule.rule_version
            or _search_failed(rule)
        ):
            self._metrics.count(EVENTS_IGNORED)
            return
        if version > rule.rule_version:
            raise RetryLater("the completion is for a rule version this row has not reached")
        if rule.state == RuleState.PENDING:
            # The registration that started this backfill has not recorded its id yet.
            raise RetryLater("the rule's registration is still being saved")
        if rule.backfill_id != backfill_id:
            self._metrics.count(EVENTS_IGNORED)  # a superseded job
            return
        last = rule.last_backfill or {}
        if last.get("backfill_id") == backfill_id:
            # Delivered twice. Resume the sweep if it was left unfinished, otherwise nothing to do.
            if (rule.checkpoint or {}).get("kind") == JOB_SWEEP:
                self._sweep(owner, rule)
            return
        checkpoint = _sweep_checkpoint(version)
        try:
            rule = self._rules.set_state(
                owner.collection_id,
                owner.rule_id,
                RuleState.READY,
                expected_rule_version=rule.rule_version,
                updated_by=SYSTEM_ACTOR,
                not_states=(RuleState.DELETING,),
                error=None,
                checkpoint=checkpoint,
                last_backfill={
                    "backfill_id": backfill_id,
                    "hit_count": hit_count,
                    "completed_at": get_current_timestamp(),
                },
            )
        except VersionConflictError:
            self._metrics.count(
                EVENTS_IGNORED
            )  # the rule changed under us; its next completion decides
            return
        self._cache[(owner.collection_id, owner.rule_id)] = rule
        self._metrics.count(BACKFILLS_COMPLETED)
        self._sweep(owner, rule)

    def _sweep(self, owner: OwnerRef, rule: Rule) -> None:
        """Remove ``rule:{id}`` written for an older version, a checkpointed page at a time."""
        cp = dict(rule.checkpoint or {})
        if cp.get("kind") != JOB_SWEEP or cp.get("version") != rule.rule_version:
            return
        version = rule.rule_version
        key = rule_inclusion_id(owner.rule_id)
        token = cp.get("token")
        processed, removed, kept = (int(cp.get(n, 0)) for n in ("processed", "removed", "kept"))
        while True:
            page = self._items.list(owner.collection_id, limit=self._page_size, token=token)
            for item in page.items:
                inclusion = item.inclusions.get(key)
                if inclusion is None:
                    continue
                if (inclusion.rule_version or 0) >= version:
                    kept += 1
                    continue
                result = self._items.rule_sweep(
                    owner.collection_id,
                    item.ref_key,
                    rule_id=owner.rule_id,
                    below_rule_version=version,
                    actor=SYSTEM_ACTOR,
                )
                if result.changed:
                    removed += 1
                else:
                    kept += 1  # a hit for the new version arrived between the read and the write
            processed += len(page.items)
            token = page.next_token
            last = rule.last_backfill or {}
            if token is None:
                hits = int(last.get("hit_count", 0))
                done = {**last, "inclusion_count": kept, "drift": abs(hits - kept)}
                if not self._save(owner, rule, checkpoint=None, last_backfill=done):
                    return
                self._metrics.count(SWEEP_REMOVED, removed)
                self._metrics.count(RULE_DRIFT_COUNT, done["drift"])
                logger.info(
                    "Rule sweep finished",
                    extra={
                        "rule_id": owner.rule_id,
                        "removed": removed,
                        "kept": kept,
                        "hits": hits,
                    },
                )
                return
            progress = {
                **cp,
                "token": token,
                "processed": processed,
                "removed": removed,
                "kept": kept,
            }
            if not self._save(owner, rule, checkpoint=progress):
                return
            if self._out_of_time():
                self._queue.send(self.tenant_id, owner.collection_id, owner.rule_id, JOB_SWEEP)
                return

    def _save(self, owner: OwnerRef, rule: Rule, **fields: Any) -> bool:
        """Save progress on the row. ``False`` when the rule moved on (new version, being deleted)."""
        try:
            self._rules.save_progress(
                owner.collection_id,
                owner.rule_id,
                expected_rule_version=rule.rule_version,
                updated_by=SYSTEM_ACTOR,
                **fields,
            )
        except VersionConflictError:
            logger.info("Rule moved on; stopping its job", extra={"rule_id": owner.rule_id})
            return False
        return True

    # --- jobs ---

    def _job(self, detail: dict[str, Any]) -> None:
        owner = OwnerRef(_text(detail, "collection_id"), _text(detail, "rule_id"))
        job = detail.get("job")
        rule = self._rule(owner, fresh=True)
        if rule is None:
            return  # deleted, or never was: nothing left to do
        if job == JOB_SWEEP:
            if rule.state != RuleState.DELETING:
                self._sweep(owner, rule)
        elif job == JOB_DELETE:
            if rule.state == RuleState.DELETING:
                self._delete(owner, rule)
        else:
            raise InvalidEvent(f"unknown rule job {job!r}")

    def _delete(self, owner: OwnerRef, rule: Rule) -> None:
        """Release every item of a deleting rule, then delete the rule row."""
        keep = rule.delete_items == KEEP
        key = rule_inclusion_id(owner.rule_id)
        cp = dict(rule.checkpoint or {})
        token = cp.get("token") if cp.get("kind") == JOB_DELETE else None
        processed, removed, kept = (int(cp.get(n, 0)) for n in ("processed", "removed", "kept"))
        while True:
            page = self._items.list(owner.collection_id, limit=self._page_size, token=token)
            for item in page.items:
                if key not in item.inclusions:
                    continue
                result = self._items.rule_release(
                    owner.collection_id,
                    item.ref_key,
                    rule_id=owner.rule_id,
                    keep=keep,
                    actor=SYSTEM_ACTOR,
                )
                if result.item is None and result.changed:
                    removed += 1
                else:
                    kept += 1
            processed += len(page.items)
            token = page.next_token
            if token is None:
                break
            progress = {
                "kind": JOB_DELETE,
                "token": token,
                "processed": processed,
                "removed": removed,
                "kept": kept,
            }
            if not self._save_deleting(owner, rule, progress):
                return
            if self._out_of_time():
                self._queue.send(self.tenant_id, owner.collection_id, owner.rule_id, JOB_DELETE)
                return
        self._rules.delete(
            owner.collection_id, owner.rule_id, expected_rule_version=rule.rule_version
        )
        self._cache[(owner.collection_id, owner.rule_id)] = None
        self._metrics.count(RULES_DELETED)
        logger.info(
            "Rule deleted",
            extra={
                "rule_id": owner.rule_id,
                "owner_ref": owner_ref(owner.collection_id, owner.rule_id),
                "mode": rule.delete_items,
                "processed": processed,
                "rows_removed": removed,
            },
        )

    def _save_deleting(self, owner: OwnerRef, rule: Rule, progress: dict[str, Any]) -> bool:
        try:
            self._rules.save_progress(
                owner.collection_id,
                owner.rule_id,
                expected_rule_version=rule.rule_version,
                updated_by=SYSTEM_ACTOR,
                not_states=(),
                checkpoint=progress,
            )
        except VersionConflictError:
            return False
        return True


def _search_failed(rule: Rule) -> bool:
    """The rule is failed because Search could not validate it: nothing it reports applies."""
    return rule.state == RuleState.FAILED and rule.failure_reason is not None


def _sweep_checkpoint(version: int) -> dict[str, Any]:
    return {
        "kind": JOB_SWEEP,
        "version": version,
        "token": None,
        "processed": 0,
        "removed": 0,
        "kept": 0,
    }


def _new_order_key() -> str:
    """A key for an item a rule creates.

    The worker has no view of the items index, so it cannot append after the current maximum.
    The key is built from the clock instead: items a rule adds list in the order they were
    added, after the items placed by hand so far, and later hand-made appends go after them.
    """
    return order_keys.key_for_time(int(time.time() * 1000))

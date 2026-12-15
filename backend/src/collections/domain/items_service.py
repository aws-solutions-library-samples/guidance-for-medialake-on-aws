"""Item commands and reads — pure Python, no AWS imports.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Items, API). The inclusion
transition table is :mod:`domain.item_transitions`; every action here is one call into the
item store, which applies it as one conditional write. Nothing here publishes an event: the
relay turns the table stream into ``CollectionItemAdded`` and ``CollectionItemRemoved``.

Three things come from outside and are injected, so this module waits for nobody:

* :class:`domain.item_access.CollectionReader`: the collection rows access decisions read
  (the hierarchy service, T3.4, supplies the real one);
* :class:`TypeRules`: what the collection's type allows (T3.11 supplies the real one; the
  default allows everything);
* :class:`ItemSearcher`: the items index, for display order and paging.

Bulk calls take up to :data:`MAX_BULK_ITEMS` entries and answer per entry. One bad entry never
fails the call, and a failed entry is safe to send again.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeVar

from domain import keys
from domain import order_keys as order
from domain.errors import (
    BatchSizeExceededError,
    CollectionValidationError,
    InvalidPageTokenError,
)
from domain.item_access import Caller, ItemAccess
from domain.models import (
    MANUAL_INCLUSION,
    MAX_BULK_ITEMS,
    RULE_INCLUSION_PREFIX,
    Collection,
    Item,
    ItemKind,
    ItemLocation,
    ItemRef,
    ItemWriteResult,
    Page,
    Transition,
)
from domain.ports import (
    REF_FOUND,
    REF_NOT_FOUND,
    AutoCoverRefresher,
    ReferenceChecker,
)
from domain.size_watch import LargeCollectionWatch
from pydantic import ValidationError

from shared_utilities.collection_access import can_read
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.refs import AssetSegmentRef, RefError, parse_ref, ref_key

logger = logging.getLogger(__name__)

#: Item rows written at the same time by one bulk call.
MAX_CONCURRENCY = 10
#: Collections a reverse lookup returns.
MAX_LOOKUP_COLLECTIONS = 100
#: By-ref rows a reverse lookup reads before it stops and reports ``truncated``.
MAX_LOOKUP_SCAN = 1000
#: Rows a rebalance reads and re-keys in one request. A larger collection keeps its long keys
#: (they still sort correctly) until it is under the bound.
REBALANCE_MAX_ITEMS = 5000
#: Rows one page of a rebalance reads.
REBALANCE_PAGE_SIZE = 500
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
CURSOR_VERSION = 1

ItemStatus = Literal["added", "removed", "restored", "moved", "skipped", "failed"]


# --- Ports ---------------------------------------------------------------------------------


class ItemStore(Protocol):
    """The item repository (``infra.item_repository.ItemRepository``)."""

    def get(self, collection_id: str, ref_key: str) -> Item | None: ...

    def get_many(self, collection_id: str, ref_keys: list[str]) -> dict[str, Item]: ...

    def add_manual(
        self, collection_id: str, ref: ItemRef, *, order_key: str, actor: str
    ) -> ItemWriteResult: ...

    def remove_manual(self, collection_id: str, ref_key: str, *, actor: str) -> ItemWriteResult: ...

    def restore(self, collection_id: str, ref_key: str, *, actor: str) -> ItemWriteResult: ...

    def set_order_key(
        self, collection_id: str, ref_key: str, order_key: str, *, actor: str
    ) -> int | None: ...

    def list_by_ref(
        self, ref_key: str, *, exact: bool = False, limit: int = 100, token: str | None = None
    ) -> Page[ItemLocation]: ...

    def list(
        self, collection_id: str, *, limit: int = 100, token: str | None = None
    ) -> Page[Item]: ...


@dataclass(frozen=True)
class TypeRuleViolation:
    """Why the collection's type refuses an item."""

    code: str
    message: str


class TypeRules(Protocol):
    """A collection type's item rules: allowed kinds, allowed media types, no duplicates."""

    def check_add(
        self,
        collection_id: str,
        refs: Sequence[ItemRef],
        known_media: Mapping[str, str] | None = None,
    ) -> dict[str, TypeRuleViolation]:
        """Violations by ref key. A ref that is absent from the result is allowed.

        ``known_media`` is the media type by asset id that the existence check already read.
        """
        ...


class PermissiveTypeRules:
    """Allows every item. Stands in until the types ticket (T3.11) supplies the real rules."""

    def check_add(
        self,
        collection_id: str,  # noqa: ARG002
        refs: Sequence[ItemRef],  # noqa: ARG002
        known_media: Mapping[str, str] | None = None,  # noqa: ARG002
    ) -> dict[str, TypeRuleViolation]:
        return {}


@dataclass(frozen=True)
class IndexPage:
    """One page of item documents from the items index."""

    documents: list[dict[str, Any]]
    #: The sort values of the last document when more follow, else ``None``.
    next_after: list[Any] | None = None


class ItemSearcher(Protocol):
    """Reads the items index (``infra.items_search.OpenSearchItemSearcher``)."""

    def last_order_key(self, tenant_id: str, collection_id: str) -> str | None:
        """The largest ``orderKey`` of the collection (excluded rows included), or ``None``."""
        ...

    def page(
        self,
        tenant_id: str,
        collection_id: str,
        *,
        excluded: bool,
        limit: int,
        search_after: list[Any] | None,
    ) -> IndexPage:
        """Documents by ``orderKey`` then ``refKey``, ``excluded`` as given."""
        ...


# --- Views ---------------------------------------------------------------------------------


def item_view(item: Item) -> dict[str, Any]:
    """An item row as the API shows it (camelCase; inclusion ids are data and stay as they are)."""
    return {
        "collectionId": item.collection_id,
        "kind": item.kind.value,
        "refKey": item.ref_key,
        "ref": item.ref,
        "inclusions": {
            inclusion_id: {
                key: value
                for key, value in (
                    ("ruleVersion", inclusion.rule_version),
                    ("seq", inclusion.seq),
                    ("addedAt", inclusion.added_at),
                    ("addedBy", inclusion.added_by),
                )
                if value is not None
            }
            for inclusion_id, inclusion in item.inclusions.items()
        },
        "excluded": item.excluded,
        "present": item.present,
        "orderKey": item.order_key,
        "itemVersion": item.item_version,
        "annotations": item.annotations,
        "createdAt": item.created_at,
        "createdBy": item.created_by,
        "updatedAt": item.updated_at,
        "updatedBy": item.updated_by,
    }


def inclusion_summary(inclusions: dict[str, Any]) -> dict[str, Any]:
    """Why an item is in the collection, without the per-inclusion bookkeeping: whether it was
    added by hand and which rules include it. Inclusion ids are ``manual`` and ``rule:{id}``."""
    return {
        "manual": MANUAL_INCLUSION in inclusions,
        "ruleIds": sorted(
            key[len(RULE_INCLUSION_PREFIX) :]
            for key in inclusions
            if key.startswith(RULE_INCLUSION_PREFIX)
        ),
    }


def _ref_from_key(kind: str | None, ref_id: str | None) -> dict[str, Any] | None:
    """The reference of an asset or an entity, from the index document alone. A segment's range
    is not in the index, so it needs the item row."""
    if not ref_id:
        return None
    if kind == "asset":
        return {"kind": "asset", "assetId": ref_id}
    if kind == "entity":
        return {"kind": "entity", "entityId": ref_id}
    return None


def document_view(document: dict[str, Any], item: Item | None = None) -> dict[str, Any]:
    """An items-index document as the list shows it.

    ``ref`` is the platform reference the item stands for (``kind``, ``assetId``, ``extent``
    with the in and out of a segment, or ``entityId``), taken from the item row; ``inclusions``
    is the provenance summary (:func:`inclusion_summary`).
    """
    ref = item.ref if item is not None and item.ref else None
    return {
        "collectionId": document.get("collectionId"),
        "kind": document.get("kind"),
        "refKey": document.get("refKey"),
        "refId": document.get("refId"),
        "ref": ref or _ref_from_key(document.get("kind"), document.get("refId")),
        "orderKey": document.get("orderKey"),
        "inclusions": inclusion_summary(document.get("inclusions") or {}),
        "excluded": bool(document.get("excluded", False)),
        "itemVersion": document.get("itemVersion"),
    }


@dataclass
class ItemResult:
    """What one entry of a bulk call, or a single-item command, did."""

    ref_key: str | None
    status: ItemStatus
    transition: Transition = Transition.NONE
    item: Item | None = None
    item_version: int | None = None
    code: str | None = None
    message: str | None = None

    def view(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "refKey": self.ref_key,
            "status": self.status,
            "transition": self.transition.value,
        }
        if self.item_version is not None:
            body["itemVersion"] = self.item_version
        if self.item is not None:
            body["item"] = item_view(self.item)
        if self.code:
            body["error"] = {"code": self.code, "message": self.message or ""}
        return body


@dataclass
class BulkOutcome:
    results: list[ItemResult] = field(default_factory=list)

    def count(self, status: ItemStatus) -> int:
        return sum(1 for r in self.results if r.status == status)

    @property
    def changed_items(self) -> list[Item]:
        """The rows the call wrote (a deleted row has none)."""
        return [
            r.item
            for r in self.results
            if r.item is not None and r.status not in ("failed", "skipped")
        ]

    def view(self) -> dict[str, Any]:
        return {
            "results": [r.view() for r in self.results],
            "items": [item_view(i) for i in self.changed_items],
            "summary": {
                "added": self.count("added"),
                "removed": self.count("removed"),
                "skipped": self.count("skipped"),
                "failed": self.count("failed"),
            },
        }


_Outcome = TypeVar("_Outcome", BulkOutcome, ItemResult)


@dataclass(frozen=True)
class ItemsListing:
    documents: list[dict[str, Any]]
    next_cursor: str | None
    #: The item rows of the page by ref key, for each item's ``ref``.
    rows: dict[str, Item] = field(default_factory=dict)

    def view(self) -> list[dict[str, Any]]:
        return [document_view(d, self.rows.get(d.get("refKey") or "")) for d in self.documents]


@dataclass(frozen=True)
class ContainingCollection:
    collection: Collection
    level: str
    ref_keys: list[str]

    def view(self) -> dict[str, Any]:
        c = self.collection
        return {
            "collectionId": c.collection_id,
            "name": c.name,
            "parentId": c.parent_id,
            "typeId": c.type_id,
            "myPermission": {"level": self.level},
            "refKeys": sorted(self.ref_keys),
        }


@dataclass(frozen=True)
class Lookup:
    collections: list[ContainingCollection]
    #: True when more collections qualify than were returned, or the scan stopped early.
    truncated: bool


# --- Cursors -------------------------------------------------------------------------------


def encode_cursor(tenant_id: str, collection_id: str, excluded: bool, after: list[Any]) -> str:
    payload = {"v": CURSOR_VERSION, "t": tenant_id, "c": collection_id, "x": excluded, "s": after}
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


def decode_cursor(token: str, tenant_id: str, collection_id: str, excluded: bool) -> list[Any]:
    """The sort values a cursor stands for. A token of another query or tenant is refused."""
    try:
        payload = json.loads(base64.urlsafe_b64decode(token.encode()))
        after = payload["s"]
        same_query = (
            payload["v"] == CURSOR_VERSION
            and payload["t"] == tenant_id
            and payload["c"] == collection_id
            and payload["x"] == excluded
        )
    except (ValueError, KeyError, TypeError, binascii.Error) as error:
        raise InvalidPageTokenError() from error
    if not same_query or not isinstance(after, list) or not after:
        raise InvalidPageTokenError()
    return after


# --- The service ---------------------------------------------------------------------------


#: Longest asset or entity id a reference may carry, and the longest ref key a caller may send.
MAX_REF_ID_LENGTH = 128
MAX_REF_KEY_LENGTH = 512
#: What an id may contain. ``#`` separates the parts of a ref key, so it is never allowed.
_REF_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.\-]*$")


class InvalidRefError(ValueError):
    """A reference is refused; the message is short and safe to show to the caller."""


def _check_ref_ids(raw: object) -> None:
    if not isinstance(raw, dict):
        return
    for field_name in ("assetId", "entityId"):
        value = raw.get(field_name)
        if value is None:
            continue
        if (
            not isinstance(value, str)
            or len(value) > MAX_REF_ID_LENGTH
            or not _REF_ID_PATTERN.match(value)
        ):
            raise InvalidRefError(
                f"{field_name} must be 1 to {MAX_REF_ID_LENGTH} letters, digits, ':', '_', '.' or '-'"
            )


_REF_KINDS = tuple(kind.value for kind in ItemKind)


def _problem_of(error: Exception) -> str:
    """A one-line reason for a refused reference: no validator text, no documentation link."""
    cause = error.__cause__
    if isinstance(error, InvalidRefError):
        return str(error)
    if isinstance(cause, ValidationError) and cause.errors():
        first = cause.errors()[0]
        kind = first.get("type", "")
        if kind in ("union_tag_invalid", "union_tag_not_found"):
            return f"kind must be one of {', '.join(_REF_KINDS)}"
        where = ".".join(str(part) for part in first.get("loc", ()) if part != "ref")
        # The union tag leads the location ("asset.assetId"); the caller knows the kind.
        head, _, rest = where.partition(".")
        if head in _REF_KINDS and rest:
            where = rest
        if kind == "missing":
            return f"{where} is required" if where else "A required field is missing"
        if kind == "extra_forbidden":
            return f"{where} is not allowed" if where else "An unknown field was sent"
        reason = str(first.get("msg", "is not valid")).removeprefix("Value error, ")
        return f"{where}: {reason}" if where else reason
    if isinstance(error, RefError) and "validation error" not in str(error):
        return str(error)
    return "The reference is not valid"


def _ref_item(raw: object) -> ItemRef:
    """An :class:`ItemRef` from a wire reference. Raises ``RefError`` or ``ValueError``."""
    _check_ref_ids(raw)
    parsed = parse_ref(raw)
    return ItemRef(
        kind=ItemKind(parsed.kind),
        ref_key=ref_key(parsed),
        ref=parsed.model_dump(mode="json", by_alias=True, exclude_none=True),
    )


def _valid_ref_key(value: object) -> bool:
    if not isinstance(value, str) or len(value) > MAX_REF_KEY_LENGTH:
        return False
    try:
        keys.owning_ref(value)
    except ValueError:
        return False
    return True


def _failure(ref_key_: str | None, error: Exception) -> ItemResult:
    if isinstance(error, MediaLakeError):
        return ItemResult(ref_key_, "failed", code=error.error_code, message=error.message)
    logger.exception("Item write failed", extra={"ref_key": ref_key_})
    return ItemResult(ref_key_, "failed", code="INTERNAL_ERROR", message="Item write failed")


class ItemsService:
    """The item commands and reads of one tenant's collections."""

    def __init__(
        self,
        store: ItemStore,
        access: ItemAccess,
        searcher: ItemSearcher,
        *,
        type_rules: TypeRules | None = None,
        references: ReferenceChecker | None = None,
        max_concurrency: int = MAX_CONCURRENCY,
        randbelow: Callable[[int], int] | None = None,
        auto_cover: AutoCoverRefresher | None = None,
        size_watch: LargeCollectionWatch | None = None,
    ) -> None:
        self._size_watch = size_watch
        self._auto_cover = auto_cover
        self._store = store
        self._access = access
        self._searcher = searcher
        self._type_rules = type_rules or PermissiveTypeRules()
        self._references = references
        self._max_concurrency = max_concurrency
        self._randbelow = randbelow

    # --- helpers ---

    def _head(self, caller: Caller, collection_id: str, outcome: _Outcome) -> _Outcome:
        """Tell the automatic cover what a write did (it recomputes only if the head changed).

        The one place the items service knows about the cover; returns ``outcome`` unchanged.
        """
        if self._auto_cover is None:
            return outcome
        results = outcome.results if isinstance(outcome, BulkOutcome) else [outcome]
        upserted: list[tuple[str, str]] = []
        removed: list[str] = []
        for result in results:
            item = result.item
            if result.status in ("failed", "skipped") or item is None or result.ref_key is None:
                continue
            if item.present:
                upserted.append((item.order_key, item.ref_key))
            else:
                removed.append(item.ref_key)
        for result in results:  # a deleted row has no item: its ref key still left the head
            if result.status == "removed" and result.item is None and result.ref_key:
                removed.append(result.ref_key)
        self._auto_cover.refresh(
            caller.tenant_id, collection_id, upserted=upserted, removed=removed
        )
        return outcome

    def _run(self, work: Sequence[Callable[[], ItemResult]]) -> list[ItemResult]:
        """Run the writes with bounded concurrency. The results keep the input order."""
        if len(work) <= 1:
            return [w() for w in work]
        with ThreadPoolExecutor(max_workers=min(self._max_concurrency, len(work))) as pool:
            return list(pool.map(lambda w: w(), work))

    def _next_key(self, previous: str | None) -> str:
        kwargs = {"randbelow": self._randbelow} if self._randbelow else {}
        return order.key_between_randomized(previous, None, **kwargs)

    def _key_between(self, lower: str | None, upper: str | None) -> str:
        kwargs = {"randbelow": self._randbelow} if self._randbelow else {}
        try:
            return order.key_between_randomized(lower, upper, **kwargs)
        except order.OrderKeyError as error:
            raise MediaLakeError(
                "The neighbours are no longer in this order; reload and try again",
                error_code="ORDER_CONFLICT",
                status_code=409,
            ) from error

    def _rebalance(self, collection_id: str, actor: str) -> bool:
        """Give every row of the collection a short key, in the order it has now.

        Reads the table rows (present or not: a removed row keeps its place for a restore),
        sorts them by ``(order_key, ref_key)`` and writes consecutive keys, each write bumping
        ``item_version`` so the index and the relay see it. Returns ``False`` without writing
        when the collection holds more than :data:`REBALANCE_MAX_ITEMS` rows. A write that fails
        raises: rows written so far keep their new keys and a later reorder finds the keys still
        long and rebalances again.
        """
        rows: list[Item] = []
        token: str | None = None
        while True:
            page = self._store.list(collection_id, limit=REBALANCE_PAGE_SIZE, token=token)
            rows.extend(page.items)
            if len(rows) > REBALANCE_MAX_ITEMS:
                logger.warning(
                    "Collection %s has more than %d rows; order keys not rebalanced",
                    collection_id,
                    REBALANCE_MAX_ITEMS,
                )
                return False
            token = page.next_token
            if token is None:
                break
        rows.sort(key=lambda row: (row.order_key, row.ref_key))
        new_keys = order.evenly_spaced(len(rows))

        def write(row: Item, key: str) -> Callable[[], None]:
            def run() -> None:
                if row.order_key != key:
                    self._store.set_order_key(collection_id, row.ref_key, key, actor=actor)

            return run

        work = [write(row, key) for row, key in zip(rows, new_keys, strict=True)]
        with ThreadPoolExecutor(max_workers=self._max_concurrency) as pool:
            for future in [pool.submit(w) for w in work]:
                future.result()
        logger.info("Rebalanced %d order keys of collection %s", len(rows), collection_id)
        return True

    @staticmethod
    def _check_bulk(entries: Sequence[object]) -> None:
        if not entries:
            raise CollectionValidationError("At least one item is required", field="items")
        if len(entries) > MAX_BULK_ITEMS:
            raise BatchSizeExceededError(
                f"At most {MAX_BULK_ITEMS} items may be sent in one call, got {len(entries)}"
            )

    # --- add ---

    def _verify_references(
        self, caller: Caller, collection_id: str, slots: list[ItemResult | ItemRef]
    ) -> dict[str, str]:
        """Refuse, in place, the references that do not exist in the caller's tenant.

        A refused slot becomes a ``failed`` result (``REF_NOT_FOUND``, or the retryable
        ``REF_CHECK_UNAVAILABLE`` when the owning service could not answer); the rest of the
        batch goes on. A reference that is already a row of this collection is not asked about:
        adding it again stays a skip. Returns the media type by asset id that was read on the way,
        for the type rules.
        """
        if self._references is None:
            return {}
        pending = [s for s in slots if isinstance(s, ItemRef)]
        if not pending:
            return {}
        held = self._store.get_many(collection_id, [r.ref_key for r in pending])
        to_check = [r for r in pending if not (r.ref_key in held and held[r.ref_key].present)]
        if not to_check:
            return {}
        answers = self._references.check(caller.tenant_id, to_check)
        checked = {r.ref_key for r in to_check}
        media: dict[str, str] = {}
        for index, slot in enumerate(slots):
            if not isinstance(slot, ItemRef) or slot.ref_key not in checked:
                continue
            answer = answers.get(slot.ref_key)
            if answer is not None and answer.status == REF_FOUND:
                if answer.media_type:
                    media[keys.owning_ref(slot.ref_key).removeprefix("ASSET#")] = answer.media_type
                continue
            if answer is not None and answer.status == REF_NOT_FOUND:
                slots[index] = ItemResult(
                    slot.ref_key,
                    "failed",
                    code="REF_NOT_FOUND",
                    message="The item does not exist",
                )
            else:
                # Unavailable, or no answer at all: nothing is stored on a guess.
                slots[index] = ItemResult(
                    slot.ref_key,
                    "failed",
                    code="REF_CHECK_UNAVAILABLE",
                    message="The item could not be checked right now; try again",
                )
        return media

    def add_items(
        self, caller: Caller, collection_id: str, raw_refs: Sequence[object]
    ) -> BulkOutcome:
        """Add by hand. ``added`` means the item is now a member through ``manual``;
        ``skipped`` means it already was."""
        self._check_bulk(raw_refs)
        self._access.require_write_contents(caller, collection_id)

        slots: list[ItemResult | ItemRef] = []
        seen: set[str] = set()
        for position, raw in enumerate(raw_refs):
            try:
                item_ref = _ref_item(raw)
            except (RefError, ValueError) as error:
                slots.append(
                    ItemResult(
                        None,
                        "failed",
                        code="INVALID_REF",
                        message=f"item {position}: {_problem_of(error)}",
                    )
                )
                continue
            if item_ref.ref_key in seen:
                slots.append(
                    ItemResult(
                        item_ref.ref_key,
                        "skipped",
                        code="DUPLICATE_IN_REQUEST",
                        message="The same item appears earlier in this request",
                    )
                )
                continue
            seen.add(item_ref.ref_key)
            slots.append(item_ref)

        known_media = self._verify_references(caller, collection_id, slots)
        candidates = [s for s in slots if isinstance(s, ItemRef)]
        violations = (
            self._type_rules.check_add(collection_id, candidates, known_media) if candidates else {}
        )
        writable: list[ItemRef] = []
        for index, slot in enumerate(slots):
            if not isinstance(slot, ItemRef):
                continue
            violation = violations.get(slot.ref_key)
            if violation is not None:
                slots[index] = ItemResult(
                    slot.ref_key, "failed", code=violation.code, message=violation.message
                )
            else:
                writable.append(slot)

        # One key per new row, in request order, all after the current last one.
        previous = (
            self._searcher.last_order_key(caller.tenant_id, collection_id) if writable else None
        )
        planned: list[tuple[ItemRef, str]] = []
        for item_ref in writable:
            previous = self._next_key(previous)
            planned.append((item_ref, previous))

        def write(item_ref: ItemRef, key: str) -> Callable[[], ItemResult]:
            def run() -> ItemResult:
                try:
                    result = self._store.add_manual(
                        collection_id, item_ref, order_key=key, actor=caller.user_id
                    )
                except Exception as error:  # noqa: BLE001 - one entry never fails the call
                    return _failure(item_ref.ref_key, error)
                if not result.changed:
                    return ItemResult(
                        item_ref.ref_key,
                        "skipped",
                        item=result.item,
                        item_version=result.item_version,
                        code="ALREADY_A_MEMBER",
                        message="The item is already in the collection",
                    )
                return ItemResult(
                    item_ref.ref_key,
                    "added",
                    transition=result.transition,
                    item=result.item,
                    item_version=result.item_version,
                )

            return run

        written = iter(self._run([write(r, k) for r, k in planned]))
        if planned and self._size_watch is not None:
            self._size_watch.observe(caller.tenant_id, collection_id)
        # A slot still holding an ItemRef was written; results come back in request order.
        return self._head(
            caller,
            collection_id,
            BulkOutcome(
                [slot if isinstance(slot, ItemResult) else next(written) for slot in slots]
            ),
        )

    # --- remove ---

    def remove_items(
        self, caller: Caller, collection_id: str, raw_ref_keys: Sequence[object]
    ) -> BulkOutcome:
        """Remove by hand. A rule-fed item becomes excluded and can be restored; any other row
        is deleted. ``skipped`` means the item was not a member by hand."""
        self._check_bulk(raw_ref_keys)
        self._access.require_write_contents(caller, collection_id)

        slots: list[ItemResult | str] = []
        seen: set[str] = set()
        for raw in raw_ref_keys:
            if not _valid_ref_key(raw):
                slots.append(
                    ItemResult(
                        raw if isinstance(raw, str) and len(raw) <= MAX_REF_KEY_LENGTH else None,
                        "failed",
                        code="INVALID_REF_KEY",
                        message="Not a reference key",
                    )
                )
            elif raw in seen:
                slots.append(
                    ItemResult(
                        raw,
                        "skipped",
                        code="DUPLICATE_IN_REQUEST",
                        message="The same item appears earlier in this request",
                    )
                )
            else:
                seen.add(raw)
                slots.append(raw)

        def remove(key: str) -> Callable[[], ItemResult]:
            def run() -> ItemResult:
                try:
                    result = self._store.remove_manual(collection_id, key, actor=caller.user_id)
                except Exception as error:  # noqa: BLE001
                    return _failure(key, error)
                if not result.changed:
                    return ItemResult(
                        key,
                        "skipped",
                        item=result.item,
                        item_version=result.item_version or None,
                        code="NOT_A_MEMBER",
                        message="The item is not in the collection by hand",
                    )
                return ItemResult(
                    key,
                    "removed",
                    transition=result.transition,
                    item=result.item,
                    item_version=result.item_version,
                )

            return run

        done = iter(self._run([remove(s) for s in slots if isinstance(s, str)]))
        return self._head(
            caller,
            collection_id,
            BulkOutcome([next(done) if isinstance(s, str) else s for s in slots]),
        )

    # --- restore ---

    def restore_item(self, caller: Caller, collection_id: str, item_ref_key: str) -> ItemResult:
        """Clear ``excluded``. Restoring an item that is not excluded changes nothing."""
        self._access.require_write_contents(caller, collection_id)
        if not _valid_ref_key(item_ref_key):
            raise CollectionValidationError("Not a reference key", field="refKey")
        result = self._store.restore(collection_id, item_ref_key, actor=caller.user_id)
        if not result.changed and result.item is None:
            raise NotFoundError("Item not found")
        status: ItemStatus = "restored" if result.changed else "skipped"
        return self._head(
            caller,
            collection_id,
            ItemResult(
                item_ref_key,
                status,
                transition=result.transition,
                item=result.item,
                item_version=result.item_version,
            ),
        )

    # --- reorder and replace ---

    def move_item(
        self,
        caller: Caller,
        collection_id: str,
        item_ref_key: str,
        *,
        after: str | None,
        before: str | None,
    ) -> ItemResult:
        """Write one ``orderKey`` between two neighbours. ``after`` is the item that must come
        before this one, ``before`` the item that must come after it. Give one to go to an end:
        only ``after`` moves it to the end, only ``before`` to the start."""
        self._access.require_write_contents(caller, collection_id)
        if after is None and before is None:
            raise CollectionValidationError("Give after, before or both", field="after")
        if item_ref_key in (after, before):
            raise CollectionValidationError(
                "An item cannot be placed next to itself", field="after"
            )
        current = self._store.get(collection_id, item_ref_key)
        if current is None or not current.present:
            raise NotFoundError("Item not found")

        def neighbour(ref: str | None, name: str) -> str | None:
            if ref is None:
                return None
            row = self._store.get(collection_id, ref)
            if row is None or not row.present:
                raise CollectionValidationError(
                    f"The {name} neighbour is not in the collection",
                    error_code="NEIGHBOUR_NOT_FOUND",
                    field=name,
                )
            return row.order_key

        lower, upper = neighbour(after, "after"), neighbour(before, "before")
        new_key = self._key_between(lower, upper)
        if order.needs_rebalance(new_key) and self._rebalance(collection_id, caller.user_id):
            # Every key changed: read the item and its neighbours again, then place it.
            current = self._store.get(collection_id, item_ref_key)
            if current is None or not current.present:
                raise NotFoundError("Item not found")
            lower, upper = neighbour(after, "after"), neighbour(before, "before")
            new_key = self._key_between(lower, upper)
        version = self._store.set_order_key(
            collection_id, item_ref_key, new_key, actor=caller.user_id
        )
        if version is None:
            raise NotFoundError("Item not found")
        moved = current.model_copy(update={"order_key": new_key, "item_version": version})
        return self._head(
            caller,
            collection_id,
            ItemResult(item_ref_key, "moved", item=moved, item_version=version),
        )

    def replace_segment(
        self, caller: Caller, collection_id: str, item_ref_key: str, raw_ref: object
    ) -> BulkOutcome:
        """Replace a segment's range: the new range keeps the old one's place."""
        self._access.require_write_contents(caller, collection_id)
        current = self._store.get(collection_id, item_ref_key)
        if current is None or not current.present:
            raise NotFoundError("Item not found")
        if current.kind is not ItemKind.ASSET_SEGMENT:
            raise CollectionValidationError("Only a segment has a range", field="ref")
        try:
            new_ref = _ref_item(raw_ref)
            parsed = parse_ref(raw_ref)
        except (RefError, ValueError) as error:
            raise CollectionValidationError(
                _problem_of(error), error_code="INVALID_REF", field="ref"
            ) from error
        old_asset = keys.owning_ref(item_ref_key)
        if not isinstance(parsed, AssetSegmentRef) or keys.owning_ref(new_ref.ref_key) != old_asset:
            raise CollectionValidationError(
                "The new range must be a segment of the same asset", field="ref"
            )
        if new_ref.ref_key == item_ref_key:
            return BulkOutcome(
                [
                    ItemResult(
                        item_ref_key, "skipped", item=current, item_version=current.item_version
                    )
                ]
            )

        # Add the new row first. If the old one then fails to go, both exist and the caller
        # retries; the call never loses the segment.
        outcome = BulkOutcome()
        try:
            added = self._store.add_manual(
                collection_id, new_ref, order_key=current.order_key, actor=caller.user_id
            )
        except Exception as error:  # noqa: BLE001
            return BulkOutcome([_failure(new_ref.ref_key, error)])
        outcome.results.append(
            ItemResult(
                new_ref.ref_key,
                "added" if added.changed else "skipped",
                transition=added.transition,
                item=added.item,
                item_version=added.item_version,
            )
        )
        try:
            removed = self._store.remove_manual(collection_id, item_ref_key, actor=caller.user_id)
        except Exception as error:  # noqa: BLE001
            outcome.results.append(_failure(item_ref_key, error))
            return outcome
        outcome.results.append(
            ItemResult(
                item_ref_key,
                "removed" if removed.changed else "skipped",
                transition=removed.transition,
                item=removed.item,
                item_version=removed.item_version,
            )
        )
        return self._head(caller, collection_id, outcome)

    # --- reads ---

    def list_items(
        self,
        caller: Caller,
        collection_id: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        excluded: bool = False,
    ) -> ItemsListing:
        """Items by ``orderKey``. Excluded items are hidden unless ``excluded`` is true."""
        self._access.require_read(caller, collection_id)
        size = min(max(limit or DEFAULT_PAGE_SIZE, 1), MAX_PAGE_SIZE)
        after = decode_cursor(cursor, caller.tenant_id, collection_id, excluded) if cursor else None
        page = self._searcher.page(
            caller.tenant_id, collection_id, excluded=excluded, limit=size, search_after=after
        )
        token = (
            encode_cursor(caller.tenant_id, collection_id, excluded, page.next_after)
            if page.next_after
            else None
        )
        rows = self._store.get_many(
            collection_id, [d["refKey"] for d in page.documents if d.get("refKey")]
        )
        return ItemsListing(page.documents, token, rows)

    def collections_for_item(self, caller: Caller, kind: str, item_id: str) -> Lookup:
        """The collections the caller can read that hold this asset (or one of its segments) or
        entity, at most :data:`MAX_LOOKUP_COLLECTIONS`."""
        prefix = {"asset": "ASSET", "entity": "ENTITY"}.get(kind)
        if prefix is None or not item_id:
            raise CollectionValidationError(
                "kind must be asset or entity and id is required", field="kind"
            )
        owner_key = f"{prefix}#{item_id}"

        locations: list[ItemLocation] = []
        token: str | None = None
        capped = False
        while True:
            page = self._store.list_by_ref(owner_key, limit=100, token=token)
            locations.extend(page.items)
            token = page.next_token
            if token is None:
                break
            if len(locations) >= MAX_LOOKUP_SCAN:
                capped = True
                break

        by_collection: dict[str, list[str]] = {}
        for location in locations:
            by_collection.setdefault(location.collection_id, []).append(location.ref_key)

        resolved = self._access.resolve_many(caller, list(by_collection))
        readable = {
            cid: (collection, access)
            for cid, (collection, access) in resolved.items()
            if can_read(access)
        }

        def present_keys(cid: str) -> tuple[str, list[str]]:
            rows = (self._store.get(cid, key) for key in by_collection[cid])
            return cid, [r.ref_key for r in rows if r is not None and r.present]

        order_ids = sorted(readable, key=lambda c: (readable[c][0].name.lower(), c))
        with ThreadPoolExecutor(max_workers=self._max_concurrency) as pool:
            checked = list(pool.map(present_keys, order_ids))
        holding = [(cid, found) for cid, found in checked if found]
        shown = holding[:MAX_LOOKUP_COLLECTIONS]
        return Lookup(
            [
                ContainingCollection(readable[cid][0], _level_name(readable[cid][1]), found)
                for cid, found in shown
            ],
            truncated=capped or len(holding) > MAX_LOOKUP_COLLECTIONS,
        )


def _level_name(access: Any) -> str:
    return access.level.name.lower()

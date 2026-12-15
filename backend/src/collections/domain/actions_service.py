"""Running a type's action — the command behind ``POST /collections/{id}/actions/{actionId}/run``.

An action is configuration on the collection's type (:mod:`domain.type_actions`). Running one
checks the caller before anything starts, and only then calls Pipelines::

    load the collection and its type ──► find the action (404 ACTION_NOT_FOUND)
        ──► the caller's access to the collection covers ``requires``       (403)
        ──► an item action also needs ``collections.items:list``             (403)
        ──► ``itemRefs`` (at most 250) are present items of the collection   (400)
        ──► Pipelines ``POST /pipelines/{id}/executions``, as the caller

A ``link`` target is answered with its route and calls nothing. A collection the caller cannot
read is a 404, as everywhere in Collections.

Pure Python: the Pipelines call is a port (:class:`PipelineRunner`), implemented in
:mod:`infra.pipelines_client`.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain import keys
from domain.errors import (
    ActionNotFoundError,
    CollectionNotFoundError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
)
from domain.item_access import Caller, ItemAccess
from domain.models import CollectionType, Item, ItemKind, TypeAction
from domain.type_actions import SLOTS

from shared_utilities.collection_access import (
    Access,
    can_delete,
    can_edit,
    can_read,
    can_share,
    can_write_contents,
)
from shared_utilities.exceptions import ForbiddenError, MediaLakeError

logger = Logger(child=True)

#: Most items one run may name (the bulk limit of the items routes).
MAX_ITEM_REFS = 250

#: Permission an item action needs besides its own ``requires``.
ITEMS_LIST_PERMISSION = "collections.items:list"

#: Permission the caller must hold for Collections to run a pipeline for them. The Pipelines
#: route requires it, and the signed call carries it as the caller's own (design: T0.5).
PIPELINES_EXECUTE_PERMISSION = "pipelines:execute"

#: Parallel consistent reads when validating a selection.
_READ_WORKERS = 8

ADMIN_PERMISSION = "collections:admin"

#: What each ``requires`` permission asks of the caller's access to the collection. A name
#: that is not here is refused, never allowed: an action can only demand what this table knows.
_READ = ("collections:read", "collections:list", ITEMS_LIST_PERMISSION)
_WRITE_CONTENTS = ("collections.items:add", "collections.items:remove")
_EDIT = ("collections:update", "collections.rules:write", "collections.rules:list")
_SHARE = ("collections.grants:add", "collections.grants:remove", "collections.grants:list")
_DELETE = ("collections:delete",)
_LEVELS: dict[str, Callable[[Access], bool]] = {
    **dict.fromkeys(_READ, can_read),
    **dict.fromkeys(_WRITE_CONTENTS, can_write_contents),
    **dict.fromkeys(_EDIT, can_edit),
    **dict.fromkeys(_SHARE, can_share),
    **dict.fromkeys(_DELETE, can_delete),
}


class PipelineCallError(Exception):
    """Pipelines answered with an error, or could not be reached (``status`` 0)."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RunStarted:
    """What Pipelines answered: an execution, or a run group for a bulk selection."""

    execution_id: str | None = None
    run_group_id: str | None = None


class PipelineRunner(Protocol):
    def run(self, pipeline_id: str, run_input: dict[str, Any], *, caller: Caller) -> RunStarted:
        """Start the pipeline as ``caller``. Raises :class:`PipelineCallError`."""
        ...


class TypeLookup(Protocol):
    def get(self, tenant_id: str, type_id: str) -> CollectionType | None: ...


class ItemLookup(Protocol):
    def get(self, collection_id: str, ref_key: str) -> Item | None: ...


@dataclass(frozen=True)
class ActionResult:
    """``route`` for a link target; otherwise the run Pipelines started."""

    route: str | None = None
    execution_id: str | None = None
    run_group_id: str | None = None


def find_action(collection_type: CollectionType, action_id: str) -> tuple[str, TypeAction]:
    """The slot and the action with this id, or ``ActionNotFoundError``."""
    for slot in SLOTS:
        for action in getattr(collection_type.actions, slot):
            if action.id == action_id:
                return slot, action
    raise ActionNotFoundError()


def _needs_items(slot: str, action: TypeAction) -> bool:
    """An item-menu or bulk-bar action acts on a selection; a toolbar one may ask for it."""
    return slot != "toolbar" or action.target.input == "items"


class ActionsService:
    def __init__(
        self,
        access: ItemAccess,
        types: TypeLookup,
        items: ItemLookup,
        runner: PipelineRunner,
        *,
        tenant_id: str,
    ) -> None:
        self._access = access
        self._types = types
        self._items = items
        self._runner = runner
        self._tenant_id = tenant_id

    def run(
        self,
        caller: Caller,
        has_permission: Callable[[str], bool],
        collection_id: str,
        action_id: str,
        item_refs: list[str] | None = None,
    ) -> ActionResult:
        found = self._access.resolve_many(caller, [collection_id]).get(collection_id)
        if found is None or not can_read(found[1]):
            raise CollectionNotFoundError()
        collection, access = found
        collection_type = self._types.get(self._tenant_id, collection.type_id)
        if collection_type is None:
            raise CollectionTypeNotFoundError()
        slot, action = find_action(collection_type, action_id)

        self._check_capability(caller, has_permission, access, action)
        wants_items = _needs_items(slot, action)
        if wants_items:
            self._require_permission(has_permission, ITEMS_LIST_PERMISSION)

        if action.target.kind == "link":
            return ActionResult(route=action.target.route)

        refs = list(dict.fromkeys(item_refs or []))
        if refs and not wants_items:
            raise CollectionValidationError(
                "This action does not take itemRefs",
                error_code="INVALID_ITEM_REFS",
                field="itemRefs",
            )
        if wants_items and not refs:
            raise CollectionValidationError(
                "This action needs at least one item",
                error_code="INVALID_ITEM_REFS",
                field="itemRefs",
            )
        items = self._present_items(collection_id, refs)
        # The Pipelines route needs the caller's own pipelines:execute; refusing here keeps the
        # denial ahead of the call.
        self._require_permission(has_permission, PIPELINES_EXECUTE_PERMISSION)

        run_input: dict[str, Any] = {"collectionId": collection_id}
        if items:
            run_input["itemRefs"] = refs
            asset_ids = _asset_ids(items)
            if asset_ids:
                run_input["assetIds"] = asset_ids
        pipeline_id = action.target.pipeline_id
        assert pipeline_id is not None  # validated when the type was written
        try:
            started = self._runner.run(pipeline_id, run_input, caller=caller)
        except PipelineCallError as error:
            raise _translate(error) from error
        return ActionResult(execution_id=started.execution_id, run_group_id=started.run_group_id)

    # --- checks ---

    @staticmethod
    def _require_permission(has_permission: Callable[[str], bool], permission: str) -> None:
        if not has_permission(permission):
            raise ForbiddenError(f"You lack the {permission} permission this action needs")

    def _check_capability(
        self,
        caller: Caller,
        has_permission: Callable[[str], bool],
        access: Access,
        action: TypeAction,
    ) -> None:
        """Both halves of ``requires``: the permission, and the access to this collection."""
        requires = action.requires
        if requires == ADMIN_PERMISSION:
            allowed = caller.is_tenant_admin
        else:
            level = _LEVELS.get(requires)
            allowed = level is not None and level(access)
        if not allowed or not has_permission(requires):
            raise ForbiddenError(f"You may not run this action ({requires} is required)")

    def _present_items(self, collection_id: str, refs: list[str]) -> list[Item]:
        if len(refs) > MAX_ITEM_REFS:
            raise CollectionValidationError(
                f"At most {MAX_ITEM_REFS} items per run",
                error_code="BATCH_TOO_LARGE",
                field="itemRefs",
            )
        found: list[Item] = []
        missing: list[str] = []
        rows: list[Item | None] = []
        if refs:
            with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
                rows = list(pool.map(lambda key: self._items.get(collection_id, key), refs))
        for ref_key, item in zip(refs, rows, strict=True):
            if item is None or not item.present:
                missing.append(ref_key)
            else:
                found.append(item)
        if missing:
            raise CollectionValidationError(
                "Some items are not in this collection",
                error_code="INVALID_ITEM_REFS",
                field="itemRefs",
                details={"refKeys": missing[:MAX_ITEM_REFS]},
            )
        return found


def _asset_ids(items: list[Item]) -> list[str]:
    """The assets the items are, or lie in (a segment names its asset). Entities add none."""
    ids: dict[str, None] = {}
    for item in items:
        if item.kind in (ItemKind.ASSET, ItemKind.ASSET_SEGMENT):
            ids[keys.owning_ref(item.ref_key).split("#", 1)[1]] = None
    return list(ids)


def _translate(error: PipelineCallError) -> MediaLakeError:
    if error.status == 403:
        return ForbiddenError("Pipelines refused to run this pipeline for you")
    if error.status == 404:
        return MediaLakeError(
            "The pipeline of this action does not exist",
            error_code="ACTION_PIPELINE_NOT_FOUND",
            status_code=404,
        )
    if 400 <= error.status < 500:
        return CollectionValidationError(
            error.message, error_code="ACTION_PIPELINE_REJECTED", details={"code": error.code}
        )
    logger.warning("Pipelines call failed", extra={"status": error.status, "code": error.code})
    return MediaLakeError(
        "Pipelines could not be reached", error_code="PIPELINES_UNAVAILABLE", status_code=502
    )

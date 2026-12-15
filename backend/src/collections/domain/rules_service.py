"""Collection rules — the commands behind ``/collections/{id}/rules`` (design: Rules).

Collections owns the rule row and its ``rule_version``. The rule document belongs to Search: it
is stored verbatim, never interpreted here, and Search validates it. A rule is a saved match in
Search under ``collection:{collectionId}:rule:{ruleId}``; the consumer in
:mod:`domain.rules_consumer` applies what Search reports.

Registering (create, and a change of the document)::

    row written (state pending, rule_version + 1) ──► Search PUT /search/saved-matches/{ownerRef}
        accepted ──► state backfilling (saved_match_id, backfill_id)
        refused  ──► state failed with the reason; the user retries with "Sync now"

Search's refusals keep their meaning. A rule Search rejects is a ``VALIDATION_ERROR`` with the
path of each violation (a rule that was never stored is not left behind on create); a tenant
at its saved-match limit is Search's own typed error. Anything else (Search down, a timeout)
leaves the row ``failed`` and the response says so.

Deleting deregisters the saved match first, then marks the row ``deleting`` and queues a
checkpointed job that releases the items (see the consumer). No event is published from here:
the relay turns the row's state changes into ``CollectionRuleStateChanged``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain.errors import (
    CollectionNotFoundError,
    CollectionValidationError,
    RuleNotFoundError,
    VersionConflictError,
)
from domain.item_access import Caller, ItemAccess
from domain.models import MAX_RULES_PER_COLLECTION, Rule, RuleState

from shared_utilities.collection_access import can_edit, can_read
from shared_utilities.exceptions import ForbiddenError, MediaLakeError

logger = Logger(child=True)

#: ``items`` values of a rule delete. ``keep`` is the default (R-R6).
KEEP = "keep"
REMOVE = "remove"
DELETE_MODES = (KEEP, REMOVE)

#: Rule documents are kept below the size a DynamoDB row and Search's own limit allow.
MAX_NAME_LENGTH = 255

#: Seconds before the first slice of a delete job runs. A hit the consumer read just before the
#: row became ``deleting`` finishes its write inside this window, so the job's pass sees it.
DELETE_JOB_DELAY_SECONDS = 15


def owner_ref(collection_id: str, rule_id: str) -> str:
    """The handle Search stores a rule under."""
    return f"collection:{collection_id}:rule:{rule_id}"


# --- Search -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Registration:
    """Search's answer to a registration or a backfill request."""

    saved_match_id: str
    backfill_id: str | None
    saved_match_version: int


class SearchCallError(Exception):
    """Search answered with an error, or could not be reached.

    ``status`` is the HTTP status (``0`` when there was no answer), ``code`` Search's error code
    (``UNAVAILABLE`` when there was no answer), ``details`` its violations or payload.
    """

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: list[dict[str, Any]] | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details

    @property
    def unavailable(self) -> bool:
        return self.status == 0 or self.status >= 500


class SearchClient(Protocol):
    """The saved-match routes of Search, called with the Collections service identity."""

    def register(self, owner_ref: str, version: int, rule: dict[str, Any]) -> Registration:
        """``PUT /search/saved-matches/{ownerRef}``."""
        ...

    def deregister(self, owner_ref: str) -> None:
        """``DELETE /search/saved-matches/{ownerRef}``. Answers the same when it was not there."""
        ...

    def backfill(self, owner_ref: str) -> Registration:
        """``POST /search/saved-matches/{ownerRef}/backfill``. 404 when not registered."""
        ...

    def preview(self, rule: dict[str, Any]) -> dict[str, Any]:
        """``POST /search/saved-matches/preview``: ``{"target", "count"}``. Stores nothing."""
        ...


class JobQueue(Protocol):
    """Where the rule jobs (sweep, delete) are queued for the consumer."""

    def send(
        self, tenant_id: str, collection_id: str, rule_id: str, job: str, *, delay: int = 0
    ) -> None: ...


class RuleStore(Protocol):
    """The part of ``infra.aux_repositories.RuleRepository`` the service uses."""

    def create(self, rule: Rule) -> Rule: ...

    def get(self, collection_id: str, rule_id: str) -> Rule | None: ...

    def list(self, collection_id: str, *, limit: int = 100, token: str | None = None) -> Any: ...

    def update(self, collection_id: str, rule_id: str, **kwargs: Any) -> Rule: ...

    def set_state(
        self, collection_id: str, rule_id: str, state: RuleState, **kwargs: Any
    ) -> Rule: ...

    def delete(
        self, collection_id: str, rule_id: str, *, expected_rule_version: int | None = None
    ) -> bool: ...


# --- Errors -------------------------------------------------------------------------------


class RuleInvalidError(MediaLakeError):
    """Search rejected the rule document (400 ``VALIDATION_ERROR``); ``details`` lists each path."""

    def __init__(self, violations: list[dict[str, Any]], message: str | None = None) -> None:
        first = violations[0] if violations else {}
        super().__init__(
            message or "The rule is not valid.",
            error_code="VALIDATION_ERROR",
            status_code=400,
            field=first.get("field") or None,
            details={"violations": violations},
        )


class RuleDeletingError(MediaLakeError):
    """The rule is being deleted and cannot be changed."""

    def __init__(self) -> None:
        super().__init__("The rule is being deleted.", error_code="RULE_DELETING", status_code=409)


class SearchUnavailableError(MediaLakeError):
    """Search could not be reached for a call whose failure leaves nothing to record."""

    def __init__(self, message: str = "Search is not available. Try again shortly.") -> None:
        super().__init__(message, error_code="SEARCH_UNAVAILABLE", status_code=502)


def _violations(error: SearchCallError) -> list[dict[str, Any]]:
    """Search's ``details`` (``[{field, message}]``) as a list of ``{field, message}``."""
    details = error.details
    if isinstance(details, list):
        return [
            {"field": str(d.get("field", "")), "message": str(d.get("message", ""))}
            for d in details
            if isinstance(d, dict)
        ]
    return [{"field": "document", "message": error.message}]


def _typed_search_error(error: SearchCallError) -> MediaLakeError | None:
    """Search's own 4xx, passed through with its code, or ``None`` for one to record as a failure."""
    if error.status in (400, 422):
        return RuleInvalidError(_violations(error), error.message)
    if 400 <= error.status < 500 and error.status not in (401, 403, 404, 408, 429):
        return MediaLakeError(
            error.message,
            error_code=error.code,
            status_code=error.status,
            details=error.details if isinstance(error.details, dict) else None,
        )
    return None


# --- The service --------------------------------------------------------------------------


@dataclass
class PreviewResult:
    target: str
    count: int


@dataclass
class RulesService:
    """The rule commands of one tenant."""

    rules: RuleStore
    access: ItemAccess
    search: SearchClient
    queue: JobQueue
    tenant_id: str
    new_id: Callable[[], str] = field(default=lambda: uuid.uuid4().hex)

    # --- access ---

    def _require_read(self, caller: Caller, collection_id: str) -> None:
        if not can_read(self.access.decide(caller, collection_id)):
            raise CollectionNotFoundError()

    def _require_edit(self, caller: Caller, collection_id: str) -> None:
        access = self.access.decide(caller, collection_id)
        if not can_read(access) or access.deleted:
            raise CollectionNotFoundError()
        if not can_edit(access):
            raise ForbiddenError("You may not change this collection's rules")

    def _get(self, collection_id: str, rule_id: str) -> Rule:
        rule = self.rules.get(collection_id, rule_id)
        if rule is None:
            raise RuleNotFoundError()
        return rule

    # --- reads ---

    def list_rules(self, caller: Caller, collection_id: str) -> list[Rule]:
        self._require_read(caller, collection_id)
        return list(self.rules.list(collection_id, limit=MAX_RULES_PER_COLLECTION + 1).items)

    def get_rule(self, caller: Caller, collection_id: str, rule_id: str) -> Rule:
        self._require_read(caller, collection_id)
        return self._get(collection_id, rule_id)

    def preview(
        self, caller: Caller, collection_id: str, document: dict[str, Any]
    ) -> PreviewResult:
        """How many documents the rule matches now. Search counts; nothing is stored.

        Needs the access that lets the caller save the rule: a count over the whole tenant is
        not something a reader of the collection is entitled to.
        """
        self._require_edit(caller, collection_id)
        try:
            answer = self.search.preview(document)
        except SearchCallError as error:
            typed = _typed_search_error(error)
            if typed is not None:
                raise typed from error
            raise SearchUnavailableError() from error
        return PreviewResult(target=str(answer.get("target", "")), count=int(answer["count"]))

    # --- registration ---

    def _failed(self, rule: Rule, reason: str, actor: str) -> Rule:
        try:
            return self.rules.set_state(
                rule.collection_id,
                rule.rule_id,
                RuleState.FAILED,
                expected_rule_version=rule.rule_version,
                updated_by=actor,
                not_states=(RuleState.DELETING,),
                error=reason[:500],
                failure_reason=None,
                failed_fields=None,
            )
        except VersionConflictError:
            # Another request changed the rule; its state is the truth now.
            return self.rules.get(rule.collection_id, rule.rule_id) or rule

    def _backfilling(self, rule: Rule, registration: Registration, actor: str) -> Rule:
        try:
            return self.rules.set_state(
                rule.collection_id,
                rule.rule_id,
                RuleState.BACKFILLING,
                expected_rule_version=rule.rule_version,
                updated_by=actor,
                not_states=(RuleState.DELETING,),
                saved_match_id=registration.saved_match_id,
                backfill_id=registration.backfill_id,
                error=None,
                failure_reason=None,
                failed_fields=None,
            )
        except VersionConflictError:
            return self.rules.get(rule.collection_id, rule.rule_id) or rule

    def _register(self, rule: Rule, actor: str, *, discard_on_invalid: bool = False) -> Rule:
        """Register the stored rule with Search. Returns the row after, or raises Search's typed error."""
        try:
            registration = self.search.register(
                owner_ref(rule.collection_id, rule.rule_id), rule.rule_version, rule.document
            )
        except SearchCallError as error:
            typed = _typed_search_error(error)
            if typed is None:
                logger.warning(
                    "Search registration failed",
                    extra={"rule_id": rule.rule_id, "status": error.status, "code": error.code},
                )
                return self._failed(rule, f"{error.code}: {error.message}", actor)
            if isinstance(typed, RuleInvalidError) and discard_on_invalid:
                # A rule that never registered and cannot is not kept as a row.
                self.rules.delete(
                    rule.collection_id, rule.rule_id, expected_rule_version=rule.rule_version
                )
            else:
                self._failed(rule, f"{error.code}: {error.message}", actor)
            raise typed from error
        return self._backfilling(rule, registration, actor)

    # --- commands ---

    def create_rule(
        self, caller: Caller, collection_id: str, *, name: str, document: dict[str, Any]
    ) -> Rule:
        self._require_edit(caller, collection_id)
        self._check_name(name)
        # The limit is enforced by the repository, atomically with the write (``rule_count``).
        rule = self.rules.create(
            Rule(
                tenant_id=self.tenant_id,
                collection_id=collection_id,
                rule_id=self.new_id(),
                name=name,
                document=document,
                created_by=caller.user_id,
                updated_by=caller.user_id,
            )
        )
        return self._register(rule, caller.user_id, discard_on_invalid=True)

    def update_rule(
        self,
        caller: Caller,
        collection_id: str,
        rule_id: str,
        *,
        name: str | None = None,
        document: dict[str, Any] | None = None,
        expected_rule_version: int | None = None,
    ) -> Rule:
        """Rename, or change the document (a new version that registers and backfills again)."""
        self._require_edit(caller, collection_id)
        if name is None and document is None:
            raise CollectionValidationError("Send a name or a document", field="document")
        if name is not None:
            self._check_name(name)
        current = self._get(collection_id, rule_id)
        if current.state == RuleState.DELETING:
            raise RuleDeletingError()
        if expected_rule_version is not None and expected_rule_version != current.rule_version:
            raise VersionConflictError("Rule was modified by another request")
        changed = document is not None and document != current.document
        updated = self.rules.update(
            collection_id,
            rule_id,
            expected_rule_version=current.rule_version,
            updated_by=caller.user_id,
            name=name,
            document=document if changed else None,
        )
        if not changed:
            return updated
        return self._register(updated, caller.user_id)

    def sync_now(self, caller: Caller, collection_id: str, rule_id: str) -> Rule:
        """Run a new backfill of the stored saved match; also the retry of a failed rule."""
        self._require_edit(caller, collection_id)
        rule = self._get(collection_id, rule_id)
        if rule.state == RuleState.DELETING:
            raise RuleDeletingError()
        actor = caller.user_id
        if rule.saved_match_id is None:
            # Never registered (the first call failed): register at the stored version.
            return self._register(rule, actor)
        # ``pending`` with no backfill id marks a request in flight: a completion that arrives
        # first is retried by the consumer, not taken for a stale one.
        rule = self.rules.set_state(
            collection_id,
            rule_id,
            RuleState.PENDING,
            expected_rule_version=rule.rule_version,
            updated_by=actor,
            not_states=(RuleState.DELETING,),
            backfill_id=None,
            error=None,
        )
        try:
            registration = self.search.backfill(owner_ref(collection_id, rule_id))
        except SearchCallError as error:
            if error.status == 404:
                # Search lost the saved match (or never had it): register it again.
                return self._register(rule, actor)
            typed = _typed_search_error(error)
            self._failed(rule, f"{error.code}: {error.message}", actor)
            if typed is not None:
                raise typed from error
            return self.rules.get(collection_id, rule_id) or rule
        return self._backfilling(rule, registration, actor)

    def delete_rule(
        self, caller: Caller, collection_id: str, rule_id: str, *, items: str = KEEP
    ) -> Rule:
        """Deregister in Search, then release the items in a checkpointed job.

        Safe to call again: a rule already ``deleting`` is deregistered again (Search answers the
        same) and its job is queued again, which resumes from the checkpoint.
        """
        if items not in DELETE_MODES:
            raise CollectionValidationError("items must be keep or remove", field="items")
        self._require_edit(caller, collection_id)
        rule = self._get(collection_id, rule_id)
        try:
            self.search.deregister(owner_ref(collection_id, rule_id))
        except SearchCallError as error:
            # Nothing has changed here yet: the user can try again.
            raise SearchUnavailableError(
                f"The rule could not be removed from Search: {error.message}"
            ) from error
        if rule.state != RuleState.DELETING:
            rule = self.rules.set_state(
                collection_id,
                rule_id,
                RuleState.DELETING,
                expected_rule_version=rule.rule_version,
                updated_by=caller.user_id,
                delete_items=items,
                checkpoint={
                    "kind": "delete",
                    "token": None,
                    "processed": 0,
                    "removed": 0,
                    "kept": 0,
                },
                error=None,
            )
        self.queue.send(
            self.tenant_id, collection_id, rule_id, "delete", delay=DELETE_JOB_DELAY_SECONDS
        )
        return rule

    @staticmethod
    def _check_name(name: str) -> None:
        if len(name) > MAX_NAME_LENGTH:
            raise CollectionValidationError(
                f"name may have at most {MAX_NAME_LENGTH} characters", field="name"
            )

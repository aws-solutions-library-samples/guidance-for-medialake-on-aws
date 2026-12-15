"""Box webhooks of webhook mode: one per watched folder, kept in place, removed with it.

In webhook mode the platform makes the connector's hooks queue and its endpoint (the address
Box is told to call). This module is what the worker does in Box:

* :func:`activate` (``webhook_activate``): checks that the endpoint refuses an unsigned
  request, writes the ``WEBHOOK#`` row ``pending`` and creates a webhook on every watched
  folder that can have one. The platform then commits the row ``active``;
* :func:`reconcile` (every safety check): every watched folder has a webhook that exists,
  points at this connector's endpoint, asks for the triggers below and is not disabled.
  A missing or drifted one is repaired, and a folder that cannot be restored is reported
  (its ``SOURCESTATE#`` row carries the error, where connector health reads it);
* :func:`ensure_folder` (a folder is watched later) and :func:`remove_folder` (it is
  unwatched);
* :func:`remove_all` (``webhook_deactivate`` and the delete's ``cleanup``).

A webhook's id is on its folder's ``SOURCESTATE#`` row (``webhook_id``), so every other part
of the worker finds this connector's webhooks from its own rows. Box lists no address and no
state in its list of webhooks, so an existing one is read with ``GET /webhooks/{id}``.

**The root folder** ("All Files", id ``0``) cannot have a webhook (Box refuses it), but a
folder's webhook also covers its subfolders. A recursive root watch therefore keeps one
webhook on each top-level folder (:func:`plan`); a top-level folder made later gets its
webhook on the next check, and one that is gone loses it. Files at the top level, and
everything else, stay on the change list, which still runs every ``reconcileIntervalMinutes``.
Box allows 1,000 webhooks: with more top-level folders than that none is created and the
``WEBHOOK#`` row's ``fallback`` says why (changes are then found by the check alone). A
non-recursive root watch has no webhook. None of this is an error.

**Whose webhook is it.** The endpoint address is unique to this connector, so a webhook whose
address is it is ours. When Box answers 409 (a webhook with this target and address already
exists) the existing one is found by listing and adopted if its address is ours; any other
conflict fails that folder with ``WEBHOOK_CONFLICT`` and touches nothing.

Nothing secret is read or written here: the signing keys are the integration's, read by the
webhooks service, never by the worker.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import scope
from box_errors import (
    BoxBadRequest,
    BoxError,
    BoxGone,
    BoxNoAccess,
    BoxNotFound,
    BoxRateLimited,
    BoxServerError,
    BoxSignInLost,
)
from errors import WorkerError
from state import (
    EFFECTIVE_WEBHOOK_STATES,
    WEBHOOK_ACTIVE,
    WEBHOOK_DEGRADED,
    WEBHOOK_PENDING,
    Rows,
    now_iso,
)

logger = logging.getLogger(__name__)

#: What Box is asked to announce on a folder (Webhooks V2). A folder's webhook also fires for
#: its subfolders. These are every trigger Box offers on a folder that changes what the
#: connector copies or reports; the webhooks service accepts exactly these (and the two
#: that name no item). ``WEBHOOK.DELETED`` is not offered on a folder, so it is not asked for.
TRIGGERS: tuple[str, ...] = (
    "FILE.UPLOADED",
    "FILE.COPIED",
    "FILE.MOVED",
    "FILE.RENAMED",
    "FILE.TRASHED",
    "FILE.DELETED",
    "FILE.RESTORED",
    "FOLDER.CREATED",
    "FOLDER.RENAMED",
    "FOLDER.MOVED",
    "FOLDER.TRASHED",
    "FOLDER.DELETED",
    "FOLDER.RESTORED",
    "FOLDER.COPIED",
)

#: The ``WEBHOOK#`` row's ``webhook_id``. A Box webhook belongs to one folder, so the row
#: stands for the connector's set of them and the connector's id names it.
SET_PREFIX = "connector:"

# Codes on a folder's ``SOURCESTATE#`` row and in the ``WEBHOOK#`` row's ``last_error``.
WEBHOOK_REFUSED = "WEBHOOK_REFUSED"
WEBHOOK_CONFLICT = "WEBHOOK_CONFLICT"
WEBHOOK_UNAVAILABLE = "WEBHOOK_UNAVAILABLE"
WEBHOOK_DEGRADED_CODE = "WEBHOOK_DEGRADED"
# Codes of an activation the worker refuses (the same names the connectors service shows).
WEBHOOK_WORKER_UNCONFIGURED = "WEBHOOK_WORKER_UNCONFIGURED"
WEBHOOK_GATE_UNVERIFIED = "WEBHOOK_GATE_UNVERIFIED"
WEBHOOK_PROVISIONING_FAILED = "WEBHOOK_PROVISIONING_FAILED"

#: What the endpoint answers a request without a valid signature.
GATE_DENIAL = {"error": "unauthorized"}
GATE_TIMEOUT_SECONDS = 10
#: ``status`` / ``enabled`` values of a Box webhook that does not deliver. Box documents
#: neither field on a webhook; a value that says so is treated as disabled all the same.
_DISABLED_STATUSES = frozenset({"disabled", "inactive", "blocked", "failed", "suspended"})
#: The most pages of Box's webhook list read to find an existing webhook (200 a page).
_ADOPT_MAX_PAGES = 10

#: Box's cap on webhooks (per application and user).
WEBHOOK_LIMIT = 1000
WEBHOOK_LIMIT_CODE = "WEBHOOK_LIMIT"
#: Set on the ``SOURCESTATE#`` row of a top-level folder that holds a webhook for a root watch.
ROOT_CHILD = "root_child"

#: Errors that end a whole check (the same ones that end the change-list read): the next
#: check begins again from the rows.
TRANSIENT = (BoxSignInLost, BoxRateLimited, BoxServerError)


@dataclass(frozen=True)
class Outcome:
    """What :func:`ensure_folder` did for one folder."""

    #: ``ok`` (exists, as expected), ``created``, ``repaired``, ``adopted``, ``root`` (cannot
    #: have one) or ``failed``.
    kind: str
    webhook_id: str | None = None
    code: str | None = None
    message: str | None = None

    @property
    def changed(self) -> bool:
        return self.kind in ("created", "repaired", "adopted")


@dataclass
class Check:
    """What one :func:`reconcile` found."""

    expected: int = 0
    ok: int = 0
    created: int = 0
    repaired: int = 0
    adopted: int = 0
    removed: int = 0
    root_watched: bool = False
    #: Every folder that should hold a webhook (the watched ones, and a root watch's top-level
    #: folders).
    refs: list[str] = field(default_factory=list)
    #: Why a root watch has no webhooks (``{code, message, folders}``), or ``None``.
    fallback: dict[str, Any] | None = None
    #: ``{folderId: {code, message}}`` of the folders that cannot have their webhook.
    errors: dict[str, dict[str, str]] = field(default_factory=dict)
    #: ``True`` when time ran out before every folder was looked at.
    partial: bool = False

    def as_result(self) -> dict[str, Any]:
        return {
            "expected": self.expected,
            "ok": self.ok,
            "created": self.created,
            "repaired": self.repaired,
            "adopted": self.adopted,
            "removed": self.removed,
            "failed": len(self.errors),
            "rootWatched": self.root_watched,
            "fallback": (self.fallback or {}).get("code"),
            "partial": self.partial,
        }


# ------------------------------------------------------------------------------ the rules


def eligible(watched: Iterable[str]) -> list[str]:
    """The watched folders that can have a webhook (everything but the root), in order."""
    return sorted(ref for ref in watched if scope.can_have_webhook(ref))


def fans_out(watched: Mapping[str, Any]) -> bool:
    """Whether the root is watched in a way a webhook on each top-level folder can serve (a
    recursive root watch)."""
    root = watched.get(scope.ROOT_FOLDER_ID)
    return root is not None and scope.covers_subfolders(root)


def known_targets(states: Mapping[str, Mapping[str, Any]], watched: Mapping[str, Any]) -> list[str]:
    """The folders that should hold a webhook, from the worker's own rows (no call to Box): the
    watched ones and, for a root watch, the top-level folders it already keeps one on."""
    refs = eligible(watched)
    if fans_out(watched):
        refs += sorted(
            ref for ref, state in states.items() if state.get(ROOT_CHILD) and ref not in refs
        )
    return refs


def in_place(states: Mapping[str, Mapping[str, Any]], refs: Iterable[str]) -> int:
    """How many of ``refs`` have a webhook their row names and no error."""
    return sum(
        1
        for ref in refs
        if states.get(ref, {}).get("webhook_id") and not states[ref].get("webhook_error")
    )


@dataclass
class Plan:
    """Where webhooks should be: ``refs`` (watched folders plus a root watch's top-level
    folders), the ``children`` among them, and why a root watch has none."""

    refs: list[str]
    children: set[str] = field(default_factory=set)
    #: ``{code, message}`` when the top-level folders could not be listed or are too many.
    problem: dict[str, Any] | None = None
    #: ``True`` when the problem is only that Box did not answer (the old webhooks stay).
    unknown: bool = False


def top_level_folders(client: Any) -> list[str]:
    """The ids of the folders directly under the root. Stops reading once there are more than
    Box allows webhooks for (the caller only needs to know that)."""
    ids: list[str] = []
    marker: str | None = None
    while True:
        entries, marker = client.list_folder_page(scope.ROOT_FOLDER_ID, marker, fields="id,type")
        ids.extend(str(e["id"]) for e in entries if e.get("type") == "folder" and e.get("id"))
        if not marker or len(ids) > WEBHOOK_LIMIT:
            return ids


def plan(client: Any, rows: Rows, watched: Mapping[str, Any]) -> Plan:
    """Where this connector's webhooks should be now. A watched folder other than the root
    holds its own. A recursive root watch lists the top-level folders (one read of Box) and
    holds one on each, unless there are more than :data:`WEBHOOK_LIMIT`: then none is made
    (``problem`` says why) and the connector finds changes by the check alone. A Box that does
    not answer leaves the known ones as they are. Raises only :data:`TRANSIENT` errors."""
    refs = eligible(watched)
    if not fans_out(watched):
        return Plan(refs)
    try:
        top = top_level_folders(client)
    except TRANSIENT:
        raise
    except BoxError as exc:
        known = [r for r, s in rows.source_states().items() if s.get(ROOT_CHILD)]
        return Plan(
            sorted({*refs, *known}),
            set(known),
            {
                "code": WEBHOOK_UNAVAILABLE,
                "message": "Box did not list the top-level folders"
                + (f" ({exc.code})" if exc.code else ""),
            },
            unknown=True,
        )
    if len(top) > WEBHOOK_LIMIT:
        return Plan(
            refs,
            set(),
            {
                "code": WEBHOOK_LIMIT_CODE,
                "message": (
                    f"More than {WEBHOOK_LIMIT} top-level folders: Box allows {WEBHOOK_LIMIT} "
                    "webhooks, so changes are found by the check alone"
                ),
                "folders": len(top),
            },
        )
    return Plan(sorted({*refs, *top}), set(top))


def refresh_counts(rows: Rows, watched: Mapping[str, Any]) -> None:
    """Write ``expected`` and ``in_place`` on the ``WEBHOOK#`` row (when there is one) from the
    worker's rows, so the numbers move as soon as a webhook is made or removed, not at the
    next check."""
    states = rows.source_states()
    refs = known_targets(states, watched)
    rows.update_webhook_row({"expected": len(refs), "in_place": in_place(states, refs)})


def drift(found: Mapping[str, Any], ref: str, address: str) -> str | None:
    """What differs between a Box webhook and the one this connector wants on folder ``ref``:
    ``"target"`` (it belongs to another item: it cannot be edited into place), ``"disabled"``,
    ``"settings"`` (address or triggers), or ``None`` when it is as expected."""
    target = found.get("target")
    if not isinstance(target, Mapping) or (
        str(target.get("id")) != ref or str(target.get("type")) != "folder"
    ):
        return "target"
    status = found.get("status")
    if found.get("enabled") is False or (
        isinstance(status, str) and status.lower() in _DISABLED_STATUSES
    ):
        return "disabled"
    if found.get("address") != address or set(found.get("triggers") or ()) != set(TRIGGERS):
        return "settings"
    return None


def own_ids(rows: Rows) -> set[str]:
    """The Box webhook ids of this connector: what its folders' rows record."""
    return {
        str(state["webhook_id"])
        for state in rows.source_states().values()
        if state.get("webhook_id")
    }


def mode_active(rows: Rows, *, hooks_queue_url: str) -> bool:
    """Whether the worker is in webhook mode: the platform set the hooks queue for it and its
    ``WEBHOOK#`` row is committed. Everything else polls (no row: activation never
    committed or was rolled back; ``pending``; ``deactivating``; a lost environment)."""
    if not hooks_queue_url:
        return False
    row = rows.webhook_row()
    return row is not None and row.get("state") in EFFECTIVE_WEBHOOK_STATES


def _problem(code: str, exc: BoxError | None = None) -> Outcome:
    message = {
        WEBHOOK_REFUSED: "Box refused to create the webhook on this folder",
        WEBHOOK_CONFLICT: "Box already has a webhook on this folder that is not this connector's",
        WEBHOOK_UNAVAILABLE: "Box did not answer when the webhook was checked",
    }[code]
    if exc is not None and exc.code:
        message = f"{message} ({exc.code})"
    return Outcome("failed", code=code, message=message)


# ------------------------------------------------------------------------- one folder


def _remember(rows: Rows, ref: str, webhook_id: str, now: str) -> None:
    rows.set_source_state(
        ref,
        {"webhook_id": webhook_id, "webhook_checked_at": now},
        removes=("webhook_error",),
    )


def _fail(rows: Rows, ref: str, outcome: Outcome, now: str) -> Outcome:
    rows.set_source_state(
        ref,
        {
            "webhook_checked_at": now,
            "webhook_error": {"code": outcome.code, "message": outcome.message},
        },
    )
    return outcome


def _read(client: Any, webhook_id: str) -> dict[str, Any] | None:
    try:
        found = client.get_webhook(webhook_id)
    except (BoxNotFound, BoxGone):
        return None
    return found if isinstance(found, dict) else None


def _delete(client: Any, webhook_id: str) -> None:
    try:
        client.delete_webhook(webhook_id)
    except (BoxNotFound, BoxGone):
        return  # already gone


def _adopt(client: Any, ref: str, address: str) -> str | None:
    """The id of an existing webhook on folder ``ref`` whose address is this connector's, or
    ``None``. Box's list names the target only, so each candidate is read."""
    seen = 0
    for entry in client.iter_webhooks():
        seen += 1
        if seen > _ADOPT_MAX_PAGES * 200:
            break
        target = entry.get("target") if isinstance(entry, Mapping) else None
        if (
            isinstance(target, Mapping)
            and str(target.get("id")) == ref
            and str(target.get("type")) == "folder"
        ):
            found = _read(client, str(entry.get("id")))
            if found is not None and found.get("address") == address:
                return str(found["id"])
    return None


def _create(client: Any, rows: Rows, ref: str, address: str, now: str) -> Outcome:
    try:
        created = client.create_webhook(ref, address, list(TRIGGERS))
    except BoxBadRequest as exc:
        if exc.status != 409:
            return _fail(rows, ref, _problem(WEBHOOK_REFUSED, exc), now)
        existing = _adopt(client, ref, address)
        if existing is None:
            return _fail(rows, ref, _problem(WEBHOOK_CONFLICT, exc), now)
        found = _read(client, existing)
        if found is None:
            return _fail(rows, ref, _problem(WEBHOOK_CONFLICT, exc), now)
        if drift(found, ref, address):
            try:
                client.update_webhook(existing, address=address, triggers=list(TRIGGERS))
            except (BoxBadRequest, BoxNotFound, BoxGone, BoxNoAccess) as bad:
                return _fail(rows, ref, _problem(WEBHOOK_REFUSED, bad), now)
        _remember(rows, ref, existing, now)
        return Outcome("adopted", webhook_id=existing)
    except BoxNoAccess as exc:
        return _fail(rows, ref, _problem(WEBHOOK_REFUSED, exc), now)
    except BoxNotFound:
        return _fail(
            rows,
            ref,
            Outcome("failed", code="SOURCE_NOT_FOUND", message="The Box folder does not exist"),
            now,
        )
    webhook_id = str((created or {}).get("id") or "")
    if not webhook_id:
        return _fail(rows, ref, _problem(WEBHOOK_REFUSED), now)
    _remember(rows, ref, webhook_id, now)
    return Outcome("created", webhook_id=webhook_id)


def ensure_folder(
    client: Any,
    rows: Rows,
    ref: str,
    address: str,
    *,
    now: Callable[[], str] = now_iso,
    known: str | None = None,
) -> Outcome:
    """Make sure folder ``ref`` has this connector's webhook: reuse the one its row names,
    repair it when it drifted or is disabled, otherwise create it (adopting an existing one
    that is ours). The root is not a failure: it answers ``root`` and does nothing.

    Raises only the transient Box errors (:data:`TRANSIENT`); a refusal is the returned
    ``failed`` outcome, recorded on the folder's row.
    """
    if not scope.can_have_webhook(ref):
        return Outcome("root")
    stamp = now()
    webhook_id = known if known is not None else str(rows.source_state(ref).get("webhook_id") or "")
    if webhook_id:
        found = _read(client, webhook_id)
        if found is not None:
            problem = drift(found, ref, address)
            if problem is None:
                _remember(rows, ref, webhook_id, stamp)
                return Outcome("ok", webhook_id=webhook_id)
            if problem != "target":
                try:
                    client.update_webhook(webhook_id, address=address, triggers=list(TRIGGERS))
                except (BoxBadRequest, BoxNotFound, BoxGone, BoxNoAccess):
                    pass  # not editable into place: it is replaced below
                else:
                    _remember(rows, ref, webhook_id, stamp)
                    return Outcome("repaired", webhook_id=webhook_id)
            _delete(client, webhook_id)
        # Gone, or replaced: the row no longer names a webhook.
        rows.set_source_state(ref, {}, removes=("webhook_id",))
        created = _create(client, rows, ref, address, stamp)
        return (
            Outcome("repaired", webhook_id=created.webhook_id)
            if created.kind == "created"
            else created
        )
    return _create(client, rows, ref, address, stamp)


def remove_folder(client: Any, rows: Rows, ref: str) -> bool:
    """Delete the Box webhook of folder ``ref`` (the one its row names) and forget it. A
    webhook Box no longer has counts as removed. ``False`` when there was none to remove."""
    webhook_id = str(rows.source_state(ref).get("webhook_id") or "")
    if not webhook_id:
        return False
    _delete(client, webhook_id)
    rows.set_source_state(
        ref, {}, removes=("webhook_id", "webhook_error", "webhook_checked_at", ROOT_CHILD)
    )
    return True


# ------------------------------------------------------------------------ the whole set


def reconcile(
    client: Any,
    rows: Rows,
    watched: Mapping[str, Any],
    address: str,
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], str] = now_iso,
) -> Check:
    """Look at every watched folder's webhook and repair what is wrong; remove the webhook of
    a folder that is not watched any more (an unwatch Box did not answer for). One read of
    Box per folder, so a check costs at most the number of folders."""
    check = Check(root_watched=scope.ROOT_FOLDER_ID in watched)
    where = plan(client, rows, watched)
    refs = where.refs
    check.refs = list(refs)
    check.expected = len(refs)
    if where.problem is not None:
        if where.unknown:
            check.errors[scope.ROOT_FOLDER_ID] = {
                "code": where.problem["code"],
                "message": where.problem["message"],
            }
        else:
            check.fallback = where.problem
    states = rows.source_states()
    # Oldest check first, so a check that runs out of time still moves every folder along.
    for ref in sorted(
        refs, key=lambda r: (str(states.get(r, {}).get("webhook_checked_at") or ""), r)
    ):
        if deadline is not None and clock() >= deadline:
            check.partial = True
            break
        if ref in where.children and not states.get(ref, {}).get(ROOT_CHILD):
            rows.set_source_state(ref, {ROOT_CHILD: True})
        outcome = ensure_folder(
            client,
            rows,
            ref,
            address,
            now=now,
            known=str(states.get(ref, {}).get("webhook_id") or ""),
        )
        if outcome.kind == "failed":
            check.errors[ref] = {
                "code": outcome.code or WEBHOOK_REFUSED,
                "message": outcome.message or "",
            }
        else:
            check.ok += 1
            if outcome.kind == "created":
                check.created += 1
            elif outcome.kind == "repaired":
                check.repaired += 1
            elif outcome.kind == "adopted":
                check.adopted += 1
    for ref, state in states.items():
        if ref in watched or ref in refs or not state.get("webhook_id"):
            continue
        if deadline is not None and clock() >= deadline:
            check.partial = True
            break
        remove_folder(client, rows, ref)
        check.removed += 1
    return check


def record_check(rows: Rows, check: Check, *, now: str) -> None:
    """Write the outcome on the ``WEBHOOK#`` row (when there is one): ``active`` while every
    expected webhook is in place, ``degraded`` with the first problem otherwise."""
    problem = next(iter(check.errors.items()), None)
    sets: dict[str, Any] = {
        "checked_at": now,
        "expected": check.expected,
        "in_place": in_place(rows.source_states(), check.refs),
    }
    removes: list[str] = []
    if check.fallback is not None:
        sets["fallback"] = check.fallback
    else:
        removes.append("fallback")
    if check.created or check.repaired or check.adopted:
        sets["repaired_at"] = now
    if problem is None and not check.partial:
        sets["state"] = WEBHOOK_ACTIVE
        removes.append("last_error")
    elif problem is not None:
        ref, error = problem
        sets["state"] = WEBHOOK_DEGRADED
        sets["last_error"] = {
            "code": WEBHOOK_DEGRADED_CODE,
            "reason": error["code"],
            "message": f"Folder {ref}: {error['message']}"[:300],
        }
    rows.update_webhook_row(
        sets,
        removes,
        states=EFFECTIVE_WEBHOOK_STATES,
    )


def mark_delivery(rows: Rows, received_at: str) -> None:
    """The newest notification the worker took, on the ``WEBHOOK#`` row (never creating it)."""
    rows.update_webhook_row({"last_delivery_at": received_at}, states=EFFECTIVE_WEBHOOK_STATES)


@dataclass
class Removal:
    removed: int = 0
    #: Webhooks that could not be removed yet (Box failed or was limiting): try again.
    pending: int = 0
    #: Webhooks that cannot be removed at all from here (the sign-in is lost, or the
    #: integration is gone): left in Box, where a call to the revoked endpoint disables them.
    left: int = 0
    timed_out: bool = False


def remove_all(
    client_factory: Callable[[], Any],
    rows: Rows,
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    give_up: tuple[type[BaseException], ...] = (BoxSignInLost, BoxNoAccess),
) -> Removal:
    """Delete every Box webhook this connector's rows name. ``client_factory`` is called
    only when there is one to delete. Each is its own write, so a call that stops resumes
    from the rows."""
    out = Removal()
    client: Any = None
    for ref, state in sorted(rows.source_states().items()):
        if not state.get("webhook_id"):
            continue
        if deadline is not None and clock() >= deadline:
            out.timed_out = True
            out.pending += 1
            continue
        try:
            if client is None:
                client = client_factory()
            remove_folder(client, rows, ref)
            out.removed += 1
        except give_up as exc:
            logger.warning(
                "Box webhook left in Box",
                extra={"folder": ref, "error_type": type(exc).__name__},
            )
            out.left += 1
        except Exception as exc:  # noqa: BLE001 — retried by the next call
            logger.warning(
                "Box webhook not removed yet",
                extra={"folder": ref, "error_type": type(exc).__name__},
            )
            out.pending += 1
    return out


# ------------------------------------------------------------------------- activation


def anonymous_gate(url: str) -> tuple[int, Any]:
    """POST a request shaped like Box's delivery, without a signature, to the endpoint and
    answer its status and JSON body: the endpoint is trusted only once it refuses this.
    No redirects, no retries, ten seconds."""
    if not url.startswith("https://"):
        raise ValueError("the webhook address is not an https URL")

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
            return None

    body = json.dumps(
        {
            "type": "webhook_event",
            "id": "00000000-0000-4000-8000-000000000000",
            "trigger": "FILE.UPLOADED",
            "source": {"id": "0", "type": "file"},
        }
    ).encode()
    request = urllib.request.Request(  # noqa: S310 — https only, checked above
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=GATE_TIMEOUT_SECONDS) as response:  # noqa: S310
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    return status, parsed


def verify_gate(url: str, gate: Callable[[str], tuple[int, Any]] = anonymous_gate) -> None:
    """Refuse to go on unless the endpoint answers an unsigned request with its own 401."""
    try:
        status, body = gate(url)
    except Exception as exc:  # noqa: BLE001 — anything but the gate's own 401 fails
        logger.warning("Webhook gate not verified", extra={"error_type": type(exc).__name__})
        raise WorkerError(
            502, WEBHOOK_GATE_UNVERIFIED, "the webhook address did not answer"
        ) from None
    if status != 401 or body != GATE_DENIAL:
        logger.warning("Webhook gate not verified", extra={"status": status})
        raise WorkerError(
            502,
            WEBHOOK_GATE_UNVERIFIED,
            "the webhook address did not refuse a request without a signature",
        )


def activate(
    client_factory: Callable[[], Any],
    rows: Rows,
    watched: Mapping[str, Any],
    *,
    event: Mapping[str, Any],
    hooks_queue_url: str,
    endpoint_url: str,
    connector_id: str,
    gate: Callable[[str], tuple[int, Any]] = anonymous_gate,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], str] = now_iso,
) -> dict[str, Any]:
    """``webhook_activate``: the platform has set the worker's environment, made the queue and
    the endpoint, and now asks the worker to subscribe to Box.

    Creates what fits in the time given; a folder not reached is created by the next safety
    check, which also corrects what Box refused. Answers ``{"webhookId": ...}`` (the
    ``WEBHOOK#`` row stands for the set). Fails, and leaves nothing created, when every
    folder it tried was refused: the connector then stays on the change list and says why.
    """
    queue = event.get("queueUrl")
    if not hooks_queue_url or queue != hooks_queue_url or not endpoint_url:
        raise WorkerError(
            409,
            WEBHOOK_WORKER_UNCONFIGURED,
            "the worker's webhook settings are not the ones being activated",
        )
    verify_gate(endpoint_url, gate)
    stamp = now()
    webhook_id = f"{SET_PREFIX}{connector_id}"
    refs = eligible(watched)
    if not rows.put_pending_webhook_row(
        {
            "webhook_id": webhook_id,
            "url": endpoint_url,
            "checked_at": stamp,
            "expected": len(refs),
        }
    ):
        raise WorkerError(
            409, WEBHOOK_PROVISIONING_FAILED, "another webhook row exists for this connector"
        )
    client = client_factory()
    where = plan(client, rows, watched)
    for child in sorted(where.children):
        rows.set_source_state(child, {ROOT_CHILD: True})
    refs = where.refs
    created = failed = tried = 0
    refusal: Outcome | None = None
    for ref in refs:
        if deadline is not None and clock() >= deadline:
            break
        tried += 1
        outcome = ensure_folder(client, rows, ref, endpoint_url, now=now)
        if outcome.kind == "failed":
            failed += 1
            refusal = refusal or outcome
        else:
            created += 1
    if tried and failed == tried:
        # Nothing could be set up: do not commit a subscription that listens to nothing.
        raise WorkerError(
            502,
            refusal.code if refusal and refusal.code else WEBHOOK_REFUSED,
            refusal.message or "",
        )
    fallback = where.problem if where.problem and not where.unknown else None
    sets: dict[str, Any] = {"expected": len(refs)}
    if fallback is not None:
        sets["fallback"] = fallback
    rows.update_webhook_row(sets)
    refresh_counts(rows, watched)
    logger.info(
        "Box webhooks activated",
        extra={"folders": len(refs), "tried": tried, "set_up": created, "failed": failed},
    )
    return {"webhookId": webhook_id}


__all__ = [
    "TRIGGERS",
    "Check",
    "Outcome",
    "Plan",
    "Removal",
    "activate",
    "anonymous_gate",
    "drift",
    "eligible",
    "ensure_folder",
    "fans_out",
    "in_place",
    "known_targets",
    "mark_delivery",
    "mode_active",
    "own_ids",
    "plan",
    "reconcile",
    "record_check",
    "refresh_counts",
    "remove_all",
    "remove_folder",
    "verify_gate",
]

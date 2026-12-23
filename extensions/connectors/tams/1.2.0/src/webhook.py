"""The store webhook of webhook mode: its configuration, mode rule and lifecycle.

In webhook mode the store's own webhook posts to this connector's endpoint on the hooks
API; the ingress verifies the key and queues a hint on the connector's hooks FIFO queue;
:mod:`translator` turns it into TAMS events. This module owns what the worker does to the
store webhook:

* :func:`webhook_mode` — the worker's own rule, from its environment and its
  ``WEBHOOK#`` row, never from the connector record;
* :meth:`Hooks.activate` — register the webhook (``webhook_activate``, synchronous, from
  the connectors service's provisioning worker before the queue's event source mapping
  is enabled): anonymous denial checked first, then the key, then ``POST``, read back,
  and the row written ``pending``;
* :meth:`Hooks.check` — repair it (``check`` messages): missing, ``error``, ``disabled``
  while not paused, any expected field changed; the rotation's second step; automatic rotation;
* :meth:`Hooks.start_rotation` — the rotation's first step (``rotate`` messages, and a ``check``
  that finds the key 30 days old): the new key and the grace for the old one in one
  ``PutSecretValue``;
* :meth:`Hooks.sync` — the filters, after a watched source's reported scope names a
  Source the filters lack;
* :meth:`Hooks.pause` / :meth:`Hooks.resume` — ``disabled`` while the administrator has
  paused the connector, ``created`` with the current key on resume;
* :meth:`Hooks.deactivate` — ``DELETE`` (``webhook_deactivate``, from the provisioning
  worker after the connectors service wrote ``deactivating``), bounded and not retried.

In webhook mode every change to the store webhook runs while handling a message on the
hooks queue, so the FIFO group serialises them with each other and with the deliveries.
The only exceptions are activation (before the mapping is enabled) and deactivation
(after ``deactivating``).

**The key is never logged, stored, returned or put on a message.** It is read from the
connector's key secret (``WEBHOOK_KEY_SECRET_ARN``) for each store call that needs it, and
every ``PUT`` carries it with the whole configuration and the four ``medialake.*`` tags,
because the store's ``PUT`` sets every omitted property and tag to its default.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from aws_lambda_powertools import Logger
from errors import WorkerError
from shared_utilities.http_exceptions import HttpClientError, HttpNotFoundError
from shared_utilities.live_sources.metrics import LiveSourceMetrics
from shared_utilities.tams import (
    TamsWebhook,
    TamsWebhookConfig,
    TamsWebhookEvent,
    TamsWebhookStatus,
)
from state import (
    ACTIVE,
    DEGRADED,
    EFFECTIVE_STATES,
    PENDING,
    REPAIRING,
    SourceState,
    WebhookRow,
    WebhookRowChanged,
    load_webhook_row,
    save_webhook_row,
)

logger = Logger(service="tams-connector", child=True)

#: Every store event the TAMS webhook standard defines: the
#: translator publishes each as its own TAMS event.
EVENTS = (
    TamsWebhookEvent.FLOWS_CREATED,
    TamsWebhookEvent.SOURCES_CREATED,
    TamsWebhookEvent.SEGMENTS_ADDED,
    TamsWebhookEvent.SEGMENTS_DELETED,
    TamsWebhookEvent.FLOWS_UPDATED,
    TamsWebhookEvent.FLOWS_DELETED,
    TamsWebhookEvent.SOURCES_UPDATED,
    TamsWebhookEvent.SOURCES_DELETED,
)
#: The header the store sends the key in, as the TAMS tools' replication webhook does.
API_KEY_NAME = "x-api-key"
#: ``medialake.role`` of the store webhook: how clean-up and the runbook find it.
ROLE = "connector-webhook"
#: The store webhook's status values that receive events.
RECEIVING = frozenset({TamsWebhookStatus.CREATED, TamsWebhookStatus.STARTED})

#: Rotate the key automatically once it is this old.
ROTATION_AGE = timedelta(days=30)
#: The second step of a rotation waits this long after the first: one ingress cache lifetime (60 s)
#: with margin, so every ingress instance knows the new key before the store sends it.
SWITCH_AFTER_SECONDS = 90
ROTATION_PHASE = "secret_rotated"
#: The webhook key's length (``GetRandomPassword``, no punctuation).
KEY_LENGTH = 64

#: Activation retries a refused key read for about 30 s: the worker role's grant on the
#: new secret may still be propagating (step 6).
KEY_READ_ATTEMPTS = 7
KEY_READ_BACKOFF_SECONDS = 5.0
#: ``webhook_deactivate``'s store ``DELETE``: 10 s connect plus read, never retried.
DEACTIVATE_TIMEOUT_SECONDS = 10

#: Error codes (EN/FR copy in the frontend's error-code translations).
WEBHOOK_WORKER_UNCONFIGURED = "WEBHOOK_WORKER_UNCONFIGURED"
WEBHOOK_GATE_UNVERIFIED = "WEBHOOK_GATE_UNVERIFIED"
WEBHOOK_KEY_UNAVAILABLE = "WEBHOOK_KEY_UNAVAILABLE"
WEBHOOK_REGISTRATION_MISMATCH = "WEBHOOK_REGISTRATION_MISMATCH"
WEBHOOK_PROVISIONING_FAILED = "WEBHOOK_PROVISIONING_FAILED"
WEBHOOK_NOT_ACTIVE = "WEBHOOK_NOT_ACTIVE"
WEBHOOK_ROTATION_IN_PROGRESS = "WEBHOOK_ROTATION_IN_PROGRESS"

#: What the hooks ingress answers a request without the key.
GATE_DENIAL = {"error": "unauthorized"}


@dataclass(frozen=True)
class HooksEnv:
    """The webhook-mode variables of the worker's environment (all set by the
    provisioning worker while the subscription exists, removed by deactivation)."""

    queue_url: str | None = None
    secret_arn: str | None = None
    endpoint_url: str | None = None


def webhook_mode(env: HooksEnv, row: WebhookRow | None) -> bool:
    """The worker's mode rule: webhook mode only with the hooks queue set and
    a committed subscription. Everything else polls: no row (activation never committed
    or rolled back), ``pending`` (not yet committed), ``deactivating`` (from the moment
    deactivation starts), or a lost environment."""
    return bool(env.queue_url) and row is not None and row.state in EFFECTIVE_STATES


def dedupe_id(*parts: str) -> str:
    """A worker-enqueued message's FIFO deduplication id: 64 hex characters, whatever the
    length of its parts (a ``sourceRef`` may be 128 characters; SQS caps the id at 128)."""
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def grace_seconds(reconcile_interval_minutes: int) -> int:
    """How long the old key stays valid after the first step: one cache lifetime
    with margin, two sweeps so one failed ``PUT`` can be retried, and 30 minutes for the
    store's retries."""
    return 90 + 2 * reconcile_interval_minutes * 60 + 1800


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _endpoint_id(url: str) -> str | None:
    """The connector endpoint's id: the last segment of ``…/hooks/{endpointId}``."""
    path = urlsplit(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] or None


@dataclass(frozen=True)
class Key:
    """The key secret's current version. ``value`` is the key: never log or keep it."""

    value: str
    version_id: str | None
    created_at: str | None
    #: The grace end of the previous key (epoch seconds), when a rotation set one.
    previous_valid_until: int | None


def _document(secret_string: Any) -> tuple[str, int | None]:
    try:
        document = json.loads(secret_string)
    except (TypeError, ValueError):
        document = None
    value = document.get("value") if isinstance(document, dict) else None
    if not isinstance(value, str) or not value:
        raise WorkerError(502, WEBHOOK_KEY_UNAVAILABLE, "the webhook key secret has no key")
    until = document.get("previousValidUntil")
    return value, until if isinstance(until, int) and not isinstance(until, bool) else None


def drift(found: TamsWebhook, expected: TamsWebhookConfig) -> list[str]:
    """The expected fields the store's webhook does not hold (status aside)."""
    have = found.config
    differs = []
    if have.url != expected.url:
        differs.append("url")
    if set(have.events) != set(expected.events):
        differs.append("events")
    if have.source_ids is None or set(have.source_ids) != set(expected.source_ids or ()):
        differs.append("source_ids")
    # 1.0.0 sends no flow filter (an absent filter matches every flow of the Sources; an
    # empty list would match none), so any flow filter the store holds is drift.
    if have.flow_ids:
        differs.append("flow_ids")
    if have.api_key_name != expected.api_key_name:
        differs.append("api_key_name")
    if have.accept_get_urls is None or tuple(have.accept_get_urls) != tuple(
        expected.accept_get_urls or ()
    ):
        differs.append("accept_get_urls")
    if dict(have.tags) != dict(expected.tags):
        differs.append("tags")
    return differs


def scope_sources(state: SourceState) -> set[str]:
    """The Sources a watched source's deliveries come from: the watched Source and the
    member Sources of its last complete snapshot."""
    return {state.source_ref, *state.renditions_scope_source_ids}


def missing_filters(row: WebhookRow | None, state: SourceState) -> bool:
    """Whether a watched source's scope names a Source the store webhook's filters lack
    (additions are synced at once). Sources only: no flow filter is sent."""
    if row is None:
        return False
    return bool(scope_sources(state) - set(row.source_ids))


class CheckFailed(Exception):
    """A ``check`` could not reach the expected state; recorded on the row."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Hooks:
    """The store webhook's lifecycle for one connector; collaborators are injectable."""

    def __init__(
        self,
        *,
        table: Any,
        pk: str,
        env: HooksEnv,
        tenant_id: str,
        connector_id: str,
        deployment: str,
        sqs: Callable[[], Any],
        secrets: Callable[[], Any],
        gate: Callable[[str], tuple[int, Any]],
        now: Callable[[], datetime],
        metrics: LiveSourceMetrics,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.table = table
        self.pk = pk
        self.env = env
        self.tenant_id = tenant_id
        self.connector_id = connector_id
        self.deployment = deployment
        self._sqs = sqs
        self._secrets = secrets
        self._gate = gate
        self._now = now
        self.metrics = metrics
        self._sleep = sleep

    # ------------------------------------------------------------- the queue

    def enqueue(self, message: Mapping[str, Any], dedupe: str) -> None:
        """One message on the hooks queue, in the connector's message group."""
        if not self.env.queue_url:
            raise WorkerError(409, WEBHOOK_NOT_ACTIVE, "the connector has no hooks queue")
        self._sqs().send_message(
            QueueUrl=self.env.queue_url,
            MessageBody=json.dumps(dict(message), separators=(",", ":")),
            MessageGroupId=self.connector_id,
            MessageDeduplicationId=dedupe,
        )

    def row(self) -> WebhookRow | None:
        return load_webhook_row(self.table, self.pk)

    def mode(self) -> tuple[bool, WebhookRow | None]:
        row = self.row()
        return webhook_mode(self.env, row), row

    # --------------------------------------------------------------- the key

    def read_key(self, *, retry_access_denied: bool = False) -> Key:
        """The key secret's ``AWSCURRENT`` version. A refused read is retried for about
        30 s at activation only; any failure is ``WEBHOOK_KEY_UNAVAILABLE``."""
        attempts = KEY_READ_ATTEMPTS if retry_access_denied else 1
        if not self.env.secret_arn:
            raise WorkerError(409, WEBHOOK_WORKER_UNCONFIGURED, "the worker has no key secret")
        for attempt in range(attempts):
            try:
                response = self._secrets().get_secret_value(SecretId=self.env.secret_arn)
                break
            except Exception as exc:  # noqa: BLE001 — classified below, never logged with a value
                code = getattr(exc, "response", {}).get("Error", {}).get("Code")
                if code == "AccessDeniedException" and attempt + 1 < attempts:
                    self._sleep(KEY_READ_BACKOFF_SECONDS)
                    continue
                logger.warning(
                    "Webhook key not readable", extra={"error": code or type(exc).__name__}
                )
                raise WorkerError(
                    502, WEBHOOK_KEY_UNAVAILABLE, "the webhook key secret could not be read"
                ) from None
        value, until = _document(response.get("SecretString"))
        created = response.get("CreatedDate")
        return Key(
            value=value,
            version_id=response.get("VersionId"),
            created_at=iso(created) if isinstance(created, datetime) else None,
            previous_valid_until=until,
        )

    def _previous_key(self) -> str:
        try:
            response = self._secrets().get_secret_value(
                SecretId=self.env.secret_arn, VersionStage="AWSPREVIOUS"
            )
        except Exception:  # noqa: BLE001 — the value is never logged
            raise WorkerError(
                502, WEBHOOK_KEY_UNAVAILABLE, "the previous webhook key could not be read"
            ) from None
        return _document(response.get("SecretString"))[0]

    def _key_for_store(self, row: WebhookRow, now: datetime) -> tuple[Key, str, bool]:
        """``(current, key to send, completes the rotation)``. While a rotation's second step
        is not yet due, the store keeps the old key, so a repair sends the old one: an
        ingress instance may not know the new one yet."""
        current = self.read_key()
        rotation = row.rotation or {}
        if rotation.get("phase") == ROTATION_PHASE:
            rotated = _parse(rotation.get("rotated_at"))
            if rotated is not None and (now - rotated).total_seconds() < SWITCH_AFTER_SECONDS:
                return current, self._previous_key(), False
            return current, current.value, True
        return current, current.value, False

    # --------------------------------------------------------- configuration

    def tags(self) -> dict[str, str]:
        return {
            "medialake.deployment": self.deployment,
            "medialake.tenant_id": self.tenant_id,
            "medialake.connector_id": self.connector_id,
            "medialake.role": ROLE,
        }

    def expected(self, states: Iterable[SourceState], *, paused: bool = False) -> TamsWebhookConfig:
        """The store webhook this connector wants: ``source_ids`` is the union of every
        watched source's scope Sources (:func:`scope_sources`), refreshed from each
        complete snapshot through the scope route; no flow filter."""
        if not self.env.endpoint_url:
            raise WorkerError(409, WEBHOOK_WORKER_UNCONFIGURED, "the worker has no endpoint URL")
        source_ids: set[str] = set()
        for state in states:
            source_ids.update(scope_sources(state))
        return TamsWebhookConfig(
            url=self.env.endpoint_url,
            events=EVENTS,
            source_ids=tuple(sorted(source_ids)),
            flow_ids=None,
            accept_get_urls=(),
            api_key_name=API_KEY_NAME,
            status=TamsWebhookStatus.DISABLED if paused else TamsWebhookStatus.CREATED,
            tags=self.tags(),
        )

    def _put(
        self,
        client: Any,
        row: WebhookRow,
        config: TamsWebhookConfig,
        now: datetime,
    ) -> WebhookRow:
        """``PUT`` the whole configuration with the key and the tags; record the filters
        sent and, when the new key went out, complete the rotation."""
        _current, key, completes = self._key_for_store(row, now)
        client.update_webhook(row.webhook_id, config, api_key_value=key, tags=self.tags())
        row = row.with_(
            source_ids=tuple(config.source_ids or ()),
            flow_ids=tuple(config.flow_ids or ()),
            store_status=config.status.value,
        )
        if completes and row.rotation:
            row = self._rotated(row)
        return row

    def _rotated(self, row: WebhookRow) -> WebhookRow:
        rotation = row.rotation or {}
        self.metrics.webhook_rotation()
        logger.info("Webhook key rotated in the store", extra={"webhook_id": row.webhook_id})
        return row.with_(
            key_version=rotation.get("version_id") or row.key_version,
            key_created_at=rotation.get("rotated_at") or row.key_created_at,
            rotation=None,
        )

    def _register(self, client: Any, config: TamsWebhookConfig, key: str) -> TamsWebhook:
        """``POST`` the webhook, then read it back: status receiving (or ``disabled`` for
        a paused connector) and every expected field equal, tags included. A mismatch, or
        any failure after the ``POST``, deletes it again."""
        created = client.create_webhook(config, api_key_value=key)
        try:
            found = client.get_webhook(created.id)
            wanted = (
                RECEIVING
                if config.status is TamsWebhookStatus.CREATED
                else {TamsWebhookStatus.DISABLED}
            )
            if found is None or found.status not in wanted or drift(found, config):
                raise WorkerError(
                    502,
                    WEBHOOK_REGISTRATION_MISMATCH,
                    "the store saved a webhook that differs from the one sent",
                )
        except BaseException:
            self._delete_quietly(client, created.id)
            raise
        return found

    @staticmethod
    def _delete_quietly(client: Any, webhook_id: str) -> None:
        try:
            client.delete_webhook(webhook_id)
        except Exception as exc:  # noqa: BLE001 — logged for the runbook
            logger.warning(
                "webhook_left_in_store",
                extra={"webhook_id": webhook_id, "error": type(exc).__name__},
            )

    # ----------------------------------------------------------- activation

    def activate(
        self,
        event: Mapping[str, Any],
        *,
        client: Callable[[], tuple[Any, str]],
        states: Iterable[SourceState],
    ) -> dict[str, Any]:
        """``webhook_activate``. ``client`` resolves and checks the write
        integration for the ``webhook`` purpose and answers ``(client, store host)``."""
        # 0. The environment activation's merge wrote, before any store call.
        queue_url = event.get("queueUrl")
        if (
            not self.env.queue_url
            or queue_url != self.env.queue_url
            or not self.env.secret_arn
            or not self.env.endpoint_url
        ):
            raise WorkerError(
                409,
                WEBHOOK_WORKER_UNCONFIGURED,
                "the worker's webhook settings are not the ones being activated",
            )
        # 1. The write integration, purpose webhook (read and write, never admin).
        store, store_host = client()
        # 2. Anonymous denial first: the endpoint must refuse a request without the key
        #    before the store is given the key.
        self._verify_gate(self.env.endpoint_url)
        # 3. The key (the worker role's grant may still be propagating).
        key = self.read_key(retry_access_denied=True)
        # 4-6. Register and read back.
        config = self.expected(states)
        found = self._register(store, config, key.value)
        # 7. The row, ``pending`` until the provisioning worker commits it.
        now = self._now()
        row = WebhookRow(
            webhook_id=found.id,
            state=PENDING,
            endpoint_id=_endpoint_id(self.env.endpoint_url),
            url=self.env.endpoint_url,
            store_host=store_host,
            source_ids=tuple(config.source_ids or ()),
            flow_ids=tuple(config.flow_ids or ()),
            store_status=found.status.value,
            checked_at=iso(now),
            key_version=key.version_id,
            key_created_at=key.created_at or iso(now),
        )
        try:
            save_webhook_row(self.table, self.pk, row, expected_state=None)
        except WebhookRowChanged:
            self._delete_quietly(store, found.id)
            raise WorkerError(
                409, WEBHOOK_PROVISIONING_FAILED, "another webhook row exists for this connector"
            ) from None
        logger.info(
            "Store webhook registered",
            extra={"webhook_id": found.id, "flows": len(row.flow_ids)},
        )
        return {"webhookId": found.id}

    def _verify_gate(self, url: str) -> None:
        try:
            status, body = self._gate(url)
        except Exception as exc:  # noqa: BLE001 — anything but the gate's own 401 fails
            logger.warning("Webhook gate not verified", extra={"error": type(exc).__name__})
            raise WorkerError(
                502, WEBHOOK_GATE_UNVERIFIED, "the webhook address did not answer"
            ) from None
        if status != 401 or body != GATE_DENIAL:
            logger.warning("Webhook gate not verified", extra={"status": status})
            raise WorkerError(
                502,
                WEBHOOK_GATE_UNVERIFIED,
                "the webhook address did not refuse a request without the key",
            )

    # --------------------------------------------------------------- repair

    def check(
        self,
        *,
        client: Callable[[], tuple[Any, str]],
        states: Iterable[SourceState],
        reconcile_minutes: int,
    ) -> dict[str, Any]:
        """``check``: repair the store webhook, then the rotation's second step or an
        automatic rotation. The outcome goes on the row; two failures in a row make it
        ``degraded``, a repair ``repairing`` and a clean check ``active``."""
        row = self.row()
        if row is None or row.state not in EFFECTIVE_STATES:
            return {"skipped": "not active" if row is None else row.state}
        now = self._now()
        before = row.state
        repaired: str | None = None
        try:
            try:
                store, _host = client()
            except WorkerError as exc:
                raise CheckFailed(exc.code, exc.message) from None
            row, repaired = self._repair(store, row, list(states), now)
            row = self._rotation_step(store, row, list(states), now, reconcile_minutes)
        except CheckFailed as exc:
            return self._check_failed(row, before, exc.code, exc.message, now)
        except WorkerError as exc:
            return self._check_failed(row, before, exc.code, exc.message, now)
        except HttpClientError as exc:
            status = getattr(exc, "upstream_status_code", None)
            return self._check_failed(
                row, before, "STORE_UNAVAILABLE", f"the store answered {status or 'an error'}", now
            )
        except Exception as exc:  # noqa: BLE001 — a check never fails the batch
            return self._check_failed(row, before, "STORE_UNAVAILABLE", type(exc).__name__, now)
        row = row.with_(checked_at=iso(now), check_failures=0, last_error=None)
        if repaired:
            row = row.with_(state=REPAIRING, repairs=row.repairs + 1, repaired_at=iso(now))
            self.metrics.webhook_repair(repaired)
            logger.info(
                "Store webhook repaired", extra={"webhook_id": row.webhook_id, "kind": repaired}
            )
        else:
            row = row.with_(state=ACTIVE)
        self._save(row, before)
        self.metrics.webhook_check(ok=True)
        return {"state": row.state, **({"repaired": repaired} if repaired else {})}

    def _repair(
        self, store: Any, row: WebhookRow, states: list[SourceState], now: datetime
    ) -> tuple[WebhookRow, str | None]:
        expected = self.expected(states, paused=row.paused)
        found = store.get_webhook(row.webhook_id)
        if found is None:
            _current, key, completes = self._key_for_store(row, now)
            created = self._register(store, expected, key)
            row = row.with_(
                webhook_id=created.id,
                source_ids=tuple(expected.source_ids or ()),
                flow_ids=tuple(expected.flow_ids or ()),
                store_status=created.status.value,
            )
            if completes and row.rotation:
                row = self._rotated(row)
            return row, "missing"
        row = row.with_(store_status=found.status.value)
        if found.status is TamsWebhookStatus.ERROR:
            row = self._put(store, row, _with_status(expected, TamsWebhookStatus.CREATED), now)
            if row.paused:
                row = self._put(store, row, expected, now)
            return row, "error"
        if found.status is TamsWebhookStatus.DISABLED and not row.paused:
            return self._put(store, row, expected, now), "disabled"
        if row.paused and found.status in RECEIVING:
            # Paused, yet the store still delivers (a pause whose PUT failed).
            return self._put(store, row, expected, now), "drift"
        if drift(found, expected):
            return self._put(store, row, expected, now), "drift"
        return row, None

    def _rotation_step(
        self,
        store: Any,
        row: WebhookRow,
        states: list[SourceState],
        now: datetime,
        reconcile_minutes: int,
    ) -> WebhookRow:
        if row.paused:
            return row  # no second step and no automatic rotation while paused
        rotation = row.rotation or {}
        if rotation.get("phase") == ROTATION_PHASE:
            rotated = _parse(rotation.get("rotated_at"))
            if rotated is not None and (now - rotated).total_seconds() >= SWITCH_AFTER_SECONDS:
                return self._put(store, row, self.expected(states), now)
            return row
        created = _parse(row.key_created_at)
        if created is not None and now - created >= ROTATION_AGE:
            return self.start_rotation(row, reconcile_minutes=reconcile_minutes, refuse=False)
        return row

    def _check_failed(
        self, row: WebhookRow, before: str, code: str, message: str, now: datetime
    ) -> dict[str, Any]:
        failures = row.check_failures + 1
        row = row.with_(
            checked_at=iso(now),
            check_failures=failures,
            last_error={"code": code, "message": message[:500]},
            state=DEGRADED if failures >= 2 else row.state,
        )
        logger.warning(
            "Store webhook check failed",
            extra={"webhook_id": row.webhook_id, "code": code, "failures": failures},
        )
        self._save(row, before)
        self.metrics.webhook_check(ok=False)
        return {"state": row.state, "code": code}

    def _save(self, row: WebhookRow, expected_state: str) -> bool:
        try:
            save_webhook_row(self.table, self.pk, row, expected_state=expected_state)
        except WebhookRowChanged:
            logger.info(
                "Webhook row changed meanwhile; nothing written",
                extra={"webhook_id": row.webhook_id},
            )
            return False
        return True

    # -------------------------------------------------------------- rotation

    def start_rotation(
        self, row: WebhookRow, *, reconcile_minutes: int, refuse: bool = True
    ) -> WebhookRow:
        """The new key and the old key's grace end in one
        ``PutSecretValue``, so an ingress can never learn the new key without the grace.
        Refused while a rotation or the previous one's grace is still running."""
        now = self._now()
        current = self.read_key()
        busy = bool(row.rotation) or (
            current.previous_valid_until is not None
            and current.previous_valid_until > int(now.timestamp())
        )
        if busy:
            if refuse:
                raise WorkerError(
                    409,
                    WEBHOOK_ROTATION_IN_PROGRESS,
                    "a key rotation or its grace period is still in progress",
                )
            return row
        secrets = self._secrets()
        new_key = secrets.get_random_password(PasswordLength=KEY_LENGTH, ExcludePunctuation=True)[
            "RandomPassword"
        ]
        written = secrets.put_secret_value(
            SecretId=self.env.secret_arn,
            SecretString=json.dumps(
                {
                    "value": new_key,
                    "previousValidUntil": int(now.timestamp()) + grace_seconds(reconcile_minutes),
                }
            ),
        )
        logger.info("Webhook key rotation started", extra={"webhook_id": row.webhook_id})
        return row.with_(
            rotation={
                "phase": ROTATION_PHASE,
                "version_id": str(written.get("VersionId") or ""),
                "rotated_at": iso(now),
            }
        )

    def rotate(self, *, reconcile_minutes: int) -> dict[str, Any]:
        """A ``rotate`` message: the first step now; the next check at least 90 s later runs
        the second step. Runs while paused too (an explicit request); the second step then waits for the
        resume."""
        row = self.row()
        if row is None or row.state not in EFFECTIVE_STATES:
            return {"skipped": "not active"}
        before = row.state
        try:
            row = self.start_rotation(row, reconcile_minutes=reconcile_minutes)
        except WorkerError as exc:
            logger.info("Rotation not started", extra={"code": exc.code})
            return {"skipped": exc.code}
        self._save(row, before)
        return {"rotation": ROTATION_PHASE}

    # ------------------------------------------------- filters, pause, resume

    def sync(self, *, client: Callable[[], tuple[Any, str]], states: Iterable[SourceState]):
        """``webhook_sync``: ``PUT`` the configuration rebuilt from every
        source's state, so a Source a snapshot just reported joins the filters."""
        row = self.row()
        if row is None or row.state not in EFFECTIVE_STATES:
            return {"skipped": "not active"}
        before = row.state
        store, _host = client()
        expected = self.expected(list(states), paused=row.paused)
        try:
            row = self._put(store, row, expected, self._now())
        except HttpNotFoundError:
            return {"skipped": "missing"}  # the next check registers it again
        self._save(row, before)
        return {"flows": len(row.flow_ids), "sources": len(row.source_ids)}

    def pause(self, *, client: Callable[[], tuple[Any, str]], states: Iterable[SourceState]):
        """A ``pause`` message: set ``paused`` first, so no later check re-enables the
        webhook, then ``PUT`` it ``disabled`` (``created`` first if it is in ``error``,
        which the store refuses to disable directly)."""
        row = self.row()
        if row is None or row.state not in EFFECTIVE_STATES:
            return {"skipped": "not active"}
        before = row.state
        row = row.with_(paused=True)
        if not self._save(row, before):
            return {"skipped": "changed"}
        store, _host = client()
        found = store.get_webhook(row.webhook_id)
        if found is None:
            return {"paused": True, "store": "missing"}  # the next check registers it disabled
        expected = self.expected(list(states), paused=True)
        now = self._now()
        if found.status is TamsWebhookStatus.ERROR:
            row = self._put(store, row, _with_status(expected, TamsWebhookStatus.CREATED), now)
        row = self._put(store, row, expected, now)
        self._save(row, before)
        return {"paused": True}

    def resume(self, *, client: Callable[[], tuple[Any, str]], states: Iterable[SourceState]):
        """A ``resume`` message: ``PUT`` ``created`` with the current key (which also
        completes a rotation waiting for its second step), then clear ``paused``."""
        row = self.row()
        if row is None or row.state not in EFFECTIVE_STATES:
            return {"skipped": "not active"}
        before = row.state
        store, _host = client()
        expected = self.expected(list(states), paused=False)
        # Gone: the next check registers it again, now that paused is clear.
        with contextlib.suppress(HttpNotFoundError):
            row = self._put(store, row, expected, self._now())
        row = row.with_(paused=False)
        self._save(row, before)
        return {"paused": False}

    # ---------------------------------------------------------- deactivation

    @staticmethod
    def deactivate(webhook_id: Any, *, client: Callable[[], tuple[Any, str]]) -> dict[str, Any]:
        """``webhook_deactivate``: ``DELETE`` the store webhook named by the event (the
        connector record and the row may already be gone). ``client`` is bounded at
        :data:`DEACTIVATE_TIMEOUT_SECONDS` and never retries. ``404`` is success."""
        if not isinstance(webhook_id, str) or not webhook_id:
            raise WorkerError(400, "INVALID_REQUEST", "webhookId is required")
        store, _host = client()
        try:
            store.delete_webhook(webhook_id)
        except HttpNotFoundError:
            return {"webhookId": webhook_id, "deleted": False}
        logger.info("Store webhook deleted", extra={"webhook_id": webhook_id})
        return {"webhookId": webhook_id, "deleted": True}


def _with_status(config: TamsWebhookConfig, status: TamsWebhookStatus) -> TamsWebhookConfig:
    from dataclasses import replace

    return replace(config, status=status)


def anonymous_gate(url: str) -> tuple[int, Any]:
    """``POST`` a valid-shape delivery to the endpoint without the key and answer its
    status and JSON body: the gate is verified only by the ingress's own ``401``
    (builder-security deploy ordering). No retries, no redirects, 10 s."""
    from shared_utilities.http_client import RETRY_DISABLED, HttpClient, HttpClientConfig

    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("the webhook address is not an https URL")
    http = HttpClient(
        HttpClientConfig(
            service_name="hooks-ingress",
            base_url=f"{parts.scheme}://{parts.netloc}",
            timeout_seconds=DEACTIVATE_TIMEOUT_SECONDS,
            retry_policy=RETRY_DISABLED,
            propagate_context=False,
            follow_redirects=False,
        )
    )
    body = {
        "event_timestamp": iso(datetime.now(UTC)),
        "event_type": TamsWebhookEvent.SEGMENTS_ADDED.value,
        "event": {"flow_id": "00000000-0000-4000-8000-000000000000", "segments": []},
    }
    try:
        response = http.request("POST", parts.path, json_body=body)
    except HttpClientError as exc:
        status = getattr(exc, "upstream_status_code", None)
        raw = getattr(exc, "response_body", None)
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = None
        return int(status or 0), parsed
    try:
        parsed = json.loads(response.body) if response.body else None
    except ValueError:
        parsed = None
    return response.status_code, parsed


__all__ = [
    "API_KEY_NAME",
    "EVENTS",
    "Hooks",
    "HooksEnv",
    "anonymous_gate",
    "dedupe_id",
    "drift",
    "grace_seconds",
    "missing_filters",
    "webhook_mode",
]

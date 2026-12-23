"""PUT /assets/<asset_id>/source-renditions — a provider's renditions of a watched source.

A connector (or, for TAMS 1.0.0, the ``source-renditions-refresh`` and
``derived-source-attach`` nodes acting for it) sends one complete snapshot of the
renditions it observed for the source an asset watches. The route turns it into
representation, component and location rows in the asset's ``REP#rep-rend-`` range,
diffs them against what is stored and writes the difference in one transaction, under a
guard on the core's ``source_renditions`` summary.

* **Provider-neutral.** A provider is a registered name (``domain.provider_facts``); its
  own facts ride in ``provider_facts`` and are validated by the registry. Nothing here
  knows TAMS.
* **Complete reads only.** ``complete`` must be true and the list may not
  be empty, so a reader that lost its list can never remove every rendition. A
  rendition the snapshot no longer names is marked ``removed`` (facts kept) and purged
  after the asset trash hold, never under a legal hold.
* **No older snapshot wins.** ``observed_at`` orders writers; an older one is ``409
  SOURCE_RENDITIONS_STALE``, the same time with other content is accepted.
* **The identity moves with the identity rendition.** The first snapshot retires the
  intake representation the registration minted and re-homes its ``source://`` identity
  location (and its ``LOCPTR``) onto the identity rendition's entry component, with the
  asset's provenance stamp.
* **One event.** A changing write publishes only ``AssetSourceRenditionsChanged``; no
  representation trigger, attribution or knowledge-base sync reacts to a rendition.

Who may write (checked by the authorizer and again here): the asset's own connector
Worker (``assets.source-renditions:write``, ``callerConnectorId`` equal to the core's
``connector_id``), or a live-source node (``assets.live-sources:write``) whose request
names the asset's connector, a connector of the provider's type that was not deleted.
No human role holds either. A derived asset is accepted only once its own store Source
is attached, and its renditions are ``produced_by.kind: derived_source``.

The technical block of each rendition is the shared shape (``domain.technical``), sent in
snake_case as stored; an entry names its component by ``component_external_id`` and the
route computes ``component_id``.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain import provider_facts as provider_facts_registry
from domain.caller_connector import (
    caller_connector_id,
    is_live_source_node,
    live_source_node_connector,
)
from domain.events import AssetSourceRenditionsChanged
from domain.lifecycle import holds_of
from domain.media_timeline import NS_PATTERN
from domain.provider_facts import FactsLevel, ProviderFacts, ProviderFactsInvalid
from domain.source_location import SourceLocationInvalid, in_trash, parse_source_uri
from domain.source_renditions import (
    MAX_TRANSACTION_ITEMS,
    PRODUCED_BY_DERIVED_SOURCE,
    PRODUCED_BY_SOURCE_OBSERVATION,
    STATE_DESCRIPTIVE,
    RenditionPurposesInvalid,
    SnapshotInvalid,
    SnapshotTooLarge,
    StoredRows,
    check_rendition_purposes,
    diff_rows,
    plan_rows,
)
from domain.technical import TechnicalInvalid
from handler import app, tracer
from infra.repositories import AssetRepository, SourceRenditionsRaced
from pydantic import Field, field_validator, model_validator

from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: A connector Worker's capability on this route (provider-neutral connectors).
SOURCE_RENDITIONS_WRITE = "assets.source-renditions:write"

#: Same retry budget as the media-timeline route.
_ATTEMPTS = 4

#: How far ahead of the server clock an observation may be.
_FUTURE_SKEW = timedelta(minutes=5)

#: A provider's own id: 1-256 printable characters, no control characters.
EXTERNAL_ID = r"^[^\x00-\x1f\x7f]{1,256}$"
_TOKEN = r"^[a-z0-9._~-]{1,128}$"  # lambda-security: not-a-secret (a regex for an id token)

SOURCE_RENDITIONS_NOT_A_SOURCE = "SOURCE_RENDITIONS_NOT_A_SOURCE"
SOURCE_RENDITIONS_NO_IDENTITY = "SOURCE_RENDITIONS_NO_IDENTITY"
SOURCE_RENDITIONS_STALE = "SOURCE_RENDITIONS_STALE"
SOURCE_RENDITIONS_TOO_LARGE = "SOURCE_RENDITIONS_TOO_LARGE"
SOURCE_RENDITIONS_EMPTY = "SOURCE_RENDITIONS_EMPTY"
RENDITION_PURPOSES_INVALID = "RENDITION_PURPOSES_INVALID"
PROVIDER_FACTS_INVALID = "PROVIDER_FACTS_INVALID"


class Timerange(BaseRequest):
    """``[start, end)`` in the asset's media-timeline clock, ns as decimal strings."""

    start: str | None = Field(default=None, pattern=NS_PATTERN)
    end: str | None = Field(default=None, pattern=NS_PATTERN)

    @model_validator(mode="after")
    def _ordered(self) -> Timerange:
        if self.start is not None and self.end is not None and int(self.start) > int(self.end):
            raise ValueError("timerange.start must not be after timerange.end")
        return self


class RenditionComponentIn(BaseRequest):
    external_id: str = Field(pattern=EXTERNAL_ID)
    kind: Literal["video", "audio", "subtitle", "data"]
    format: str | None = Field(default=None, max_length=64)
    provider_facts: ProviderFacts | None = None


class RenditionIn(BaseRequest):
    external_id: str = Field(pattern=EXTERNAL_ID)
    purposes: list[str] = Field(default_factory=list, max_length=4)
    label: str | None = Field(default=None, max_length=256)
    description: str | None = Field(default=None, max_length=1024)
    state: Literal["growing", "stopped", "descriptive"]
    timerange: Timerange | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    #: What the provider's playback descriptor loads for this rendition (TAMS: the root
    #: flow, which differs from the external id for a ladder rung). Default external_id.
    playback_ref: str | None = Field(default=None, pattern=EXTERNAL_ID)
    #: The shared technical shape (``domain.technical``), snake_case as stored. Entries
    #: name their component by ``component_external_id``.
    technical: dict = Field(default_factory=dict)
    components: list[RenditionComponentIn] = Field(min_length=1, max_length=24)
    provider_facts: ProviderFacts | None = None

    @model_validator(mode="after")
    def _media(self) -> RenditionIn:
        ids = [c.external_id for c in self.components]
        if len(set(ids)) != len(ids):
            raise ValueError(f"rendition {self.external_id!r}: component external ids repeat")
        if self.state != STATE_DESCRIPTIVE and (
            self.timerange is None or self.timerange.start is None
        ):
            raise ValueError(
                f"rendition {self.external_id!r} holds media and needs timerange.start"
            )
        return self


class PutSourceRenditionsRequest(BaseRequest):
    provider: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    #: Required for a live-source node: the connector it acts for.
    connector_id: str | None = Field(default=None, max_length=128)
    source_ref: str = Field(pattern=_TOKEN)
    store: str = Field(pattern=_TOKEN)
    endpoint: str = Field(max_length=512)
    observed_at: datetime
    #: The writer's refresh interval; the playback gate allows twice it.
    refresh_interval_seconds: int = Field(default=3600, ge=60, le=86400)
    #: Only a complete read is ever sent.
    complete: Literal[True]
    playing_external_id: str | None = Field(default=None, pattern=EXTERNAL_ID)
    renditions: list[RenditionIn] = Field(default_factory=list, max_length=32)

    @field_validator("endpoint")
    @classmethod
    def _https(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("endpoint must be an https:// URL")
        if parts.username or parts.password or "@" in parts.netloc:
            raise ValueError("endpoint must not carry credentials")
        if parts.query or parts.fragment:
            raise ValueError("endpoint must not carry a query")
        return value

    @field_validator("observed_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("observed_at must carry a time zone")
        if value - datetime.now(UTC) > _FUTURE_SKEW:
            raise ValueError("observed_at is in the future")
        return value

    @model_validator(mode="after")
    def _unique(self) -> PutSourceRenditionsRequest:
        ids = [r.external_id for r in self.renditions]
        if len(set(ids)) != len(ids):
            raise ValueError("rendition external ids repeat")
        if self.playing_external_id is not None and self.playing_external_id not in ids and ids:
            raise ValueError("playingExternalId must name one of the renditions")
        return self


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _facts(
    facts: ProviderFacts | None, provider: str, level: FactsLevel, where: str
) -> dict | None:
    if facts is None:
        return None
    if facts.provider != provider:
        raise ProviderFactsInvalid(f"{where}.provider_facts.provider must be {provider!r}")
    try:
        return provider_facts_registry.REGISTRY.validate(facts, level)
    except ProviderFactsInvalid as exc:
        raise ProviderFactsInvalid(f"{where}.{exc}") from exc


def _check_entry_providers(technical: dict, provider: str, where: str) -> None:
    entries = []
    if isinstance(technical.get("video"), dict):
        entries.append(technical["video"])
    for name in ("audio", "text"):
        if isinstance(technical.get(name), list):
            entries.extend(e for e in technical[name] if isinstance(e, dict))
    for entry in entries:
        facts = entry.get("provider_facts")
        if isinstance(facts, dict) and facts.get("provider") != provider:
            raise ProviderFactsInvalid(
                f"{where}.technical: provider_facts.provider must be {provider!r}"
            )


def _snapshot(body: PutSourceRenditionsRequest) -> dict:
    """The request as the domain wants it: snake_case, facts normalised (step 1)."""
    if body.provider not in provider_facts_registry.REGISTRY.providers():
        raise ProviderFactsInvalid(f"provider {body.provider!r} is not registered")
    renditions = []
    for r in body.renditions:
        where = f"renditions[{r.external_id}]"
        _check_entry_providers(r.technical, body.provider, where)
        renditions.append(
            {
                "external_id": r.external_id,
                "purposes": list(r.purposes),
                "label": r.label,
                "description": r.description,
                "state": r.state,
                "timerange": None if r.timerange is None else r.timerange.model_dump(),
                "created_at": _iso(r.created_at),
                "updated_at": _iso(r.updated_at),
                "playback_ref": r.playback_ref,
                "technical": dict(r.technical),
                "provider_facts": _facts(
                    r.provider_facts, body.provider, FactsLevel.RENDITION, where
                ),
                "components": [
                    {
                        "external_id": c.external_id,
                        "kind": c.kind,
                        "format": c.format,
                        "provider_facts": _facts(
                            c.provider_facts, body.provider, FactsLevel.COMPONENT, where
                        ),
                    }
                    for c in r.components
                ],
            }
        )
    return {
        "provider": body.provider,
        "source_ref": body.source_ref,
        "store": body.store,
        "endpoint": body.endpoint,
        "observed_at": _iso(body.observed_at),
        "playing_external_id": body.playing_external_id,
        "renditions": renditions,
    }


def _writer(ctx, core: dict, body: PutSourceRenditionsRequest) -> str:
    """The connector this write is made for; raises 403 for anyone else."""
    if getattr(ctx, "is_service", False) is not True:
        raise ForbiddenError("Source renditions are written only by the source's connector")
    worker = caller_connector_id(ctx)
    if worker is not None:
        if not ctx.has_permission(SOURCE_RENDITIONS_WRITE):
            raise ForbiddenError(f"Writing source renditions requires {SOURCE_RENDITIONS_WRITE}")
        if worker != core.get("connector_id"):
            raise ForbiddenError("This asset belongs to another connector")
        if body.connector_id is not None and body.connector_id != worker:
            raise ForbiddenError("connectorId must name the calling connector")
        return worker
    if is_live_source_node(ctx):
        connector = live_source_node_connector(
            ctx, core, body.connector_id, connector_type=body.provider
        )
        if connector is None:
            raise ForbiddenError(
                "A live-source node writes renditions only for the asset's own connector"
            )
        return connector
    raise ForbiddenError("Source renditions are written only by the source's connector")


def _observed_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


@app.put("/assets/<asset_id>/source-renditions")
@tracer.capture_method
def put_source_renditions(asset_id: str):
    """Write one complete renditions snapshot."""
    ctx = get_current_context()
    body = parse_request_body(app, PutSourceRenditionsRequest)
    if not body.renditions:
        return error_response(
            status_code=400,
            code=SOURCE_RENDITIONS_EMPTY,
            message="A snapshot names at least one rendition; nothing is removed by an empty one",
        )
    try:
        snapshot = _snapshot(body)
        check_rendition_purposes(snapshot["renditions"], body.playing_external_id)
    except RenditionPurposesInvalid as exc:
        logger.warning("source renditions purposes refused", extra={"asset_id": asset_id})
        return error_response(status_code=400, code=RENDITION_PURPOSES_INVALID, message=str(exc))
    except ProviderFactsInvalid as exc:
        logger.warning("source renditions provider facts refused", extra={"asset_id": asset_id})
        return error_response(status_code=400, code=PROVIDER_FACTS_INVALID, message=str(exc))
    observed_ms = _observed_ms(body.observed_at)

    for _ in range(_ATTEMPTS):
        outcome = _attempt(ctx, asset_id, body, snapshot, observed_ms)
        if outcome is not None:
            return outcome
    logger.warning("source renditions write kept racing", extra={"asset_id": asset_id})
    return error_response(
        status_code=409,
        code="CONFLICT",
        message="The asset's renditions kept changing under this write; retry it",
    )


def _attempt(
    ctx, asset_id: str, body: PutSourceRenditionsRequest, snapshot: dict, observed_ms: int
):
    """One pass of steps 2 to 10; ``None`` asks the caller to retry from step 2."""
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if in_trash(core):
        raise NotFoundError(f"Asset {asset_id} not found")
    writer = _writer(ctx, core, body)
    derived = bool(core.get("source_asset_id"))
    if not core.get("source_ref") or (derived and not core.get("source_location_attached_at")):
        logger.warning(
            "source renditions for an asset with no source", extra={"asset_id": asset_id}
        )
        return error_response(
            status_code=409,
            code=SOURCE_RENDITIONS_NOT_A_SOURCE,
            message="This asset watches no source of its own",
        )
    if body.source_ref != core.get("source_ref"):
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="sourceRef must name the asset's source",
            field="sourceRef",
        )
    summary = core.get("source_renditions") or {}
    if (
        summary.get("provider")
        and summary.get("provider") != body.provider
        and summary.get("connector_id") == writer
    ):
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="provider differs from the provider of this connector's earlier snapshots",
            field="provider",
        )
    stored_ms = summary.get("observed_at_ms")
    if stored_ms is not None and int(stored_ms) > observed_ms:
        logger.info("source renditions snapshot is stale", extra={"asset_id": asset_id})
        return _stale()

    stored = StoredRows(
        _repository.list_rep_rows(ctx.tenant_id, asset_id), source_ref=core.get("source_ref")
    )
    identity = stored.identity_location
    if identity is None:
        logger.error(
            "source renditions: the asset has no identity location", extra={"asset_id": asset_id}
        )
        return error_response(
            status_code=409,
            code=SOURCE_RENDITIONS_NO_IDENTITY,
            message="This asset has no source identity location",
        )
    try:
        identity_store, _ = parse_source_uri(str(identity.get("uri") or ""))
    except SourceLocationInvalid:
        identity_store = None
    if body.store != identity_store or body.endpoint != (identity.get("locator") or {}).get(
        "endpoint"
    ):
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="store and endpoint must be those of the asset's source",
            field="store" if body.store != identity_store else "endpoint",
        )

    now_iso = utc_iso()
    try:
        plan = plan_rows(
            snapshot,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            stored=stored,
            produced_by_kind=(
                PRODUCED_BY_DERIVED_SOURCE if derived else PRODUCED_BY_SOURCE_OBSERVATION
            ),
            connector_id=writer,
            now_iso=now_iso,
        )
    except ProviderFactsInvalid as exc:
        logger.warning("source renditions provider facts refused", extra={"asset_id": asset_id})
        return error_response(status_code=400, code=PROVIDER_FACTS_INVALID, message=str(exc))
    except (TechnicalInvalid, SnapshotInvalid) as exc:
        logger.info("source renditions snapshot refused", extra={"asset_id": asset_id})
        return error_response(status_code=400, code="VALIDATION_ERROR", message=str(exc))
    except SnapshotTooLarge as exc:
        logger.error("source renditions row too large", extra={"asset_id": asset_id})
        return error_response(status_code=413, code=SOURCE_RENDITIONS_TOO_LARGE, message=str(exc))

    diff = diff_rows(
        stored,
        plan,
        now_iso=now_iso,
        now_epoch=time.time(),
        # Any hold on the asset suspends the purge, as it does the asset's own.
        legal_hold=bool(holds_of(core)),
    )
    if diff.item_count() > MAX_TRANSACTION_ITEMS:
        diff.defer_purges()
    if diff.item_count() > MAX_TRANSACTION_ITEMS:
        logger.error(
            "source renditions snapshot over the transaction limit",
            extra={"asset_id": asset_id, "items": diff.item_count()},
        )
        return error_response(
            status_code=413,
            code=SOURCE_RENDITIONS_TOO_LARGE,
            message=f"This snapshot needs {diff.item_count()} writes; at most "
            f"{MAX_TRANSACTION_ITEMS} fit one transaction",
        )

    revision = int(summary.get("revision") or 0) + (1 if diff.changed else 0)
    removed_ids = sorted(
        rep_id
        for rep_id in stored.rendition_ids()
        if rep_id not in plan.rep_ids.values() and rep_id not in diff.purged
    )
    new_summary = {
        "revision": revision,
        "provider": body.provider,
        "observed_at": snapshot["observed_at"],
        "observed_at_ms": observed_ms,
        "written_at": now_iso,
        "connector_id": writer,
        "refresh_interval_seconds": body.refresh_interval_seconds,
        "playing_external_id": body.playing_external_id,
        "playing_representation_id": plan.playing_rep_id,
        "identity_representation_id": plan.identity_rep_id,
        "retired_intake_representation_id": diff.retired_intake_id
        or summary.get("retired_intake_representation_id"),
        "representation_count": len(plan.rep_ids) + len(removed_ids),
        "removed_count": len(removed_ids),
    }
    try:
        if not diff.changed:
            _repository.advance_source_renditions(
                ctx.tenant_id,
                asset_id,
                caller=writer,
                observed_at_ms=observed_ms,
                summary=new_summary,
            )
        else:
            _repository.write_source_renditions(
                ctx.tenant_id,
                asset_id,
                caller=writer,
                observed_at_ms=observed_ms,
                summary=new_summary,
                puts=diff.puts,
                deletes=sorted(diff.deletes | diff.purge_deletes),
                identity_delete=diff.identity_delete,
                identity_update=diff.identity_update,
                identity_pointer=_pointer(plan) if diff.identity_put is not None else None,
            )
    except SourceRenditionsRaced as exc:
        return _after_race(ctx, asset_id, exc.reason, observed_ms)

    if not diff.changed:
        return json_response(data={"changed": False, "revision": revision})
    logger.info(
        "source renditions written",
        extra={
            "asset_id": asset_id,
            "revision": revision,
            "added": len(diff.added),
            "updated": len(diff.updated),
            "removed": len(diff.removed),
            "restored": len(diff.restored),
            "purged": len(diff.purged),
            "retired_intake": diff.retired_intake_id,
        },
    )
    _announce(ctx, core, body, snapshot, new_summary, diff, summary)
    return json_response(
        data={
            "changed": True,
            "revision": revision,
            "added": diff.added,
            "updated": diff.updated,
            "removed": diff.removed,
            "restored": diff.restored,
            "purged": diff.purged,
        }
    )


def _pointer(plan) -> dict:
    row = plan.rows[plan.identity_key]
    return {
        "provider": row["provider"],
        "uri": row["uri"],
        "representation_id": row["representation_id"],
        "component_id": row["component_id"],
        "location_id": row["location_id"],
        "connector_id": row.get("connector_id"),
    }


def _stale():
    return error_response(
        status_code=409,
        code=SOURCE_RENDITIONS_STALE,
        message="A newer renditions snapshot is already stored",
    )


def _after_race(ctx, asset_id: str, reason: str, observed_ms: int):
    """Stale → 409; a pointer another asset holds → 409; anything else retries."""
    if reason == "pointer":
        logger.error(
            "source renditions: the identity pointer names another asset",
            extra={"asset_id": asset_id},
        )
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="The asset's source identity is held by another asset",
        )
    if reason == "core":
        core = _repository.find_meta_core(ctx.tenant_id, asset_id) or {}
        stored_ms = (core.get("source_renditions") or {}).get("observed_at_ms")
        if stored_ms is not None and int(stored_ms) > observed_ms:
            logger.info("source renditions snapshot is stale", extra={"asset_id": asset_id})
            return _stale()
    return None


def _announce(ctx, core: dict, body, snapshot: dict, summary: dict, diff, previous: dict) -> None:
    """Publish ``AssetSourceRenditionsChanged`` after the commit (step 10).

    A failed publish is logged at error and the write stands: the next changing write
    republishes, and the indexer re-reads the asset whole.
    """
    event_id = publish_event(
        AssetSourceRenditionsChanged(
            asset_id=str(core["asset_id"]),
            tenant_id=ctx.tenant_id,
            connector_id=str(summary["connector_id"] or ""),
            source_ref=str(core.get("source_ref") or ""),
            provider=body.provider,
            observed_at=str(snapshot["observed_at"]),
            revision=int(summary["revision"]),
            representation_count=int(summary["representation_count"]),
            added=list(diff.added),
            updated=list(diff.updated),
            removed=list(diff.removed),
            restored=list(diff.restored),
            purged=list(diff.purged),
            playing_external_id=body.playing_external_id,
            previous_playing_external_id=previous.get("playing_external_id"),
            identity_representation_id=str(summary.get("identity_representation_id") or ""),
            retired_representation_id=diff.retired_intake_id,
        )
    )
    if event_id is None and os.environ.get("EVENT_BUS_NAME"):
        logger.error(
            "AssetSourceRenditionsChanged was not published; the next changing write republishes",
            extra={"asset_id": core["asset_id"]},
        )

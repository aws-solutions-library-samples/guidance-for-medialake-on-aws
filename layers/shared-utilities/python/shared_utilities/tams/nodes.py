"""What the TAMS pipeline nodes share (live-source to).

The six nodes of the TAMS Default Pipelines package (``live-source-timeline``,
``derived-source-write``, ``derived-source-attach``, ``source-renditions-refresh``,
``live-source-availability``, ``derived-source-purge``) are thin: the TAMS logic is in
this layer, so the nodes, the connector and the media service cannot drift.

* :class:`Platform`: the Media Lake routes the nodes call, as ``live-source-node``
  (``X-Source-Service``; the authorizer binds the pipeline's role to it when the body
  holds one of these nodes). Every write names the connector it acts for,
  and the routes check it against the asset.
* :func:`open_store`: a store client for the connector's read or write integration:
  ``GET /connectors/{id}`` names the integrations, ``POST /integrations/{id}/resolve``
  answers the secret ARN (never the value), Secrets Manager answers the value, and the
  write rule (:func:`shared_utilities.tams.credentials.write_credential_problem`) is
  applied before any write. A client is kept per warm container for
  :data:`STORE_CACHE_SECONDS`, so its store token is reused until its refresh margin.
* :func:`append_due`: ``derived-source-write``'s batch rule (decision 35).
* :func:`origin_from_asset` / :func:`origin_from_snapshot`: the Flows of the rendition
  a derived asset mirrors.

Nothing here logs a URL, a token or a secret, and nothing returns one.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from shared_utilities.http_exceptions import (
    HttpClientError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)
from shared_utilities.live_sources.derivation import NANOS
from shared_utilities.tams.auth import TamsAuthenticationError
from shared_utilities.tams.credentials import (
    TamsCredentialsError,
    store_host,
    tams_config_from_credentials,
    write_credential_problem,
)
from shared_utilities.tams.http import TamsHttpClient, TamsHttpClientConfig, TamsResponseError

#: The service identity the TAMS nodes call as.
LIVE_SOURCE_NODE = "live-source-node"
#: Header naming which of its identities a node acts as; ``pipeline-node`` otherwise.
SOURCE_SERVICE_HEADER = "X-Source-Service"
#: Read only by the released ``live-source-timeline`` 1.0.0, which cannot be edited. Newer
#: versions take the clock from the watched source (``live_sources.clock``).
CLOCK = {"kind": "epoch_tai"}
#: The integration provider a TAMS connector's integrations carry.
PROVIDER = "tams"

#: ``appendBatchSegments`` bounds (decision 35): 25 keeps a due run within one run's
#: 4 posts of 25 segments per Flow.
APPEND_BATCH_SEGMENTS = (1, 25)
DEFAULT_APPEND_BATCH_SEGMENTS = 1

#: How long a resolved store client is kept per warm container (the node SDK's secret
#: cache, 15 minutes); a rotated secret is read again after it.
STORE_CACHE_SECONDS = 900

#: ``renditionRefreshMinutes`` when the connector leaves it unset (the connector's
#: defaults: 60 in webhook mode, 10 when polling).
WEBHOOK_RENDITION_REFRESH_MINUTES = 60
POLL_RENDITION_REFRESH_MINUTES = 10


# ----------------------------------------------------------------------- platform


class PlatformCallError(Exception):
    """A Media Lake route answered something other than success.

    ``status`` 0 is a transport failure. ``code`` is the route's error code.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message

    @property
    def retryable(self) -> bool:
        """Whether a later attempt may succeed (5xx, 429, no answer)."""
        return self.status == 0 or self.status == 429 or self.status >= 500


class Platform:
    """The Media Lake routes a TAMS node calls, for one connector.

    ``http`` is the node's signed client (``ctx.http``); ``base_url`` the platform API's
    invoke URL including its stage (``PLATFORM_API_BASE_URL``).
    """

    def __init__(self, http: Any, base_url: str, *, connector_id: str) -> None:
        if http is None or not base_url:
            raise PlatformCallError(
                0, "PLATFORM_UNCONFIGURED", "The platform API is not configured"
            )
        self._http = http
        self._base = base_url.rstrip("/")
        self.connector_id = connector_id

    # -- transport ------------------------------------------------------------------

    def call(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> dict:
        """``data`` of a successful answer; raise :class:`PlatformCallError` otherwise."""
        kwargs: dict[str, Any] = {"headers": {SOURCE_SERVICE_HEADER: LIVE_SOURCE_NODE}}
        if body is not None:
            kwargs["json"] = dict(body)
        try:
            response = getattr(self._http, method.lower())(f"{self._base}{path}", **kwargs)
        except Exception as exc:
            raise PlatformCallError(0, "PLATFORM_UNAVAILABLE", type(exc).__name__) from None
        status = int(getattr(response, "status_code", 0) or 0)
        try:
            payload = response.json() if getattr(response, "content", b"x") else {}
        except ValueError:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        if 200 <= status < 300:
            data = payload.get("data")
            return data if isinstance(data, dict) else {}
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        raise PlatformCallError(
            status,
            str(error.get("code") or f"HTTP_{status}"),
            str(error.get("message") or f"The platform answered {status}")[:300],
        )

    # -- reads ----------------------------------------------------------------------

    def get_asset(self, asset_id: str) -> dict:
        return self.call("GET", f"/assets/{quote(asset_id, safe='')}")

    def get_connector(self) -> dict:
        return self.call("GET", f"/connectors/{quote(self.connector_id, safe='')}")

    def watched_source(self, source_ref: str) -> dict:
        """The watched source's entry of ``GET /connectors/{id}/sources`` (config, stats)."""
        data = self.call("GET", f"/connectors/{quote(self.connector_id, safe='')}/sources")
        for item in data.get("items") or []:
            if isinstance(item, dict) and str(item.get("sourceRef") or "") == source_ref:
                return item
        raise PlatformCallError(
            404, "SOURCE_NOT_WATCHED", f"Connector {self.connector_id} does not watch {source_ref}"
        )

    def resolve_integration(self, integration_id: str) -> dict:
        return self.call("POST", f"/integrations/{quote(integration_id, safe='')}/resolve", {})

    # -- writes ---------------------------------------------------------------------

    def put_media_timeline(self, asset_id: str, body: Mapping[str, Any]) -> dict:
        return self.call(
            "PUT",
            f"/assets/{quote(asset_id, safe='')}/media-timeline",
            {**body, "connectorId": self.connector_id},
        )

    def register_derived(
        self,
        *,
        source_asset_id: str,
        rule_id: str,
        method: str,
        start: int | str,
        end: int | str,
        label: str | None = None,
        origin_external_id: str | None = None,
        storage_location: Mapping[str, Any] | None = None,
    ) -> tuple[str, str]:
        """``POST /assets`` with ``derivedFrom``: ``(asset id, decision)``.

        Idempotent on ``(source, ruleId, range.start)``: a repeat answers ``no_op`` with
        the asset already made. With ``storage_location`` it is the attach of the
        derived asset's own store Source.
        """
        derived_from: dict[str, Any] = {
            "assetId": source_asset_id,
            "ruleId": rule_id,
            "method": method,
            "range": {"start": str(start), "end": str(end)},
        }
        if label:
            derived_from["label"] = label
        if origin_external_id:
            derived_from["originRendition"] = {"externalId": origin_external_id}
        body: dict[str, Any] = {
            # As the connector Worker registered them earlier: the node acts for it.
            "source": "connector",
            "connectorId": self.connector_id,
            "derivedFrom": derived_from,
        }
        if storage_location is not None:
            body["storageLocation"] = dict(storage_location)
        data = self.call("POST", "/assets", body)
        asset_id = str(data.get("assetId") or "")
        if not asset_id:
            raise PlatformCallError(502, "DERIVED_NOT_REGISTERED", "No asset id was answered")
        return asset_id, str(data.get("decision") or "")

    def put_source_renditions(self, asset_id: str, body: Mapping[str, Any]) -> dict:
        return self.call(
            "PUT",
            f"/assets/{quote(asset_id, safe='')}/source-renditions",
            {**body, "connector_id": self.connector_id},
        )

    def put_scope(
        self,
        source_ref: str,
        *,
        source_ids: Iterable[str],
        flow_ids: Iterable[str],
        playing_external_id: str,
        playing_flow_ids: Iterable[str],
    ) -> dict:
        return self.call(
            "PUT",
            f"/connectors/{quote(self.connector_id, safe='')}/sources/"
            f"{quote(source_ref, safe='')}/scope",
            {
                "source_ids": list(source_ids),
                "flow_ids": list(flow_ids),
                "playing_external_id": playing_external_id,
                "playing_flow_ids": list(playing_flow_ids),
            },
        )


def connector_settings(connector: Mapping[str, Any]) -> dict[str, Any]:
    """The connector's settings (``config``) from ``GET /connectors/{id}``."""
    config = connector.get("config")
    return dict(config) if isinstance(config, Mapping) else {}


def rendition_refresh_seconds(connector: Mapping[str, Any]) -> int:
    """The connector's effective ``renditionRefreshMinutes`` times 60."""
    settings = connector_settings(connector)
    minutes = settings.get("renditionRefreshMinutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int | float) or minutes <= 0:
        minutes = (
            WEBHOOK_RENDITION_REFRESH_MINUTES
            if settings.get("ingestMode") == "webhook"
            else POLL_RENDITION_REFRESH_MINUTES
        )
    return int(minutes) * 60


def deployment_name(resource_prefix: str, environment: str) -> str:
    """The connector Worker's ``DEPLOYMENT_NAME`` (``{prefix}-{env}``): in every id and
    tag of a derived asset's own store Source, so the nodes and the connector agree."""
    if not resource_prefix or not environment:
        return ""
    return f"{resource_prefix}-{environment}"


# -------------------------------------------------------------------------- store


class StoreAccessError(Exception):
    """The connector's store cannot be used as asked; a retry does not change it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Store:
    """A store client for one connector integration and the store it reaches."""

    client: Any
    endpoint: str
    #: The store's host: the ``store`` of a ``source://`` identity.
    host: str
    integration_id: str


_STORES: dict[tuple[str, str, str], tuple[float, Store]] = {}


def clear_store_cache() -> None:
    _STORES.clear()


def _secret_config(
    platform: Platform,
    integration_id: str,
    *,
    secrets: Any,
    register: Callable[[str], None] | None,
) -> TamsHttpClientConfig:
    data = platform.resolve_integration(integration_id)
    if str(data.get("provider") or "").casefold() != PROVIDER:
        raise StoreAccessError(
            "INTEGRATION_NOT_TAMS", f"Integration {integration_id} is not a TAMS integration"
        )
    arn = str(data.get("secretArn") or "")
    if not arn:
        raise StoreAccessError("INTEGRATION_UNRESOLVED", "The integration has no secret reference")
    try:
        answer = secrets.get_secret_value(
            SecretId=arn, VersionStage=str(data.get("versionStage") or "AWSCURRENT")
        )
    except Exception as exc:
        raise PlatformCallError(
            503,
            "INTEGRATION_SECRET_UNREADABLE",
            f"The secret could not be read ({type(exc).__name__})",
        ) from None
    raw = answer.get("SecretString") if isinstance(answer, Mapping) else None
    try:
        parsed = json.loads(raw or "")
    except (TypeError, ValueError):
        raise StoreAccessError(
            "INTEGRATION_INCOMPLETE", "The TAMS credentials are not JSON"
        ) from None
    if register is not None and isinstance(parsed, Mapping):
        for key in ("clientSecret",):
            if isinstance(parsed.get(key), str) and parsed[key]:
                register(parsed[key])
    try:
        return tams_config_from_credentials(parsed)
    except TamsCredentialsError as exc:
        raise StoreAccessError(
            "INTEGRATION_INCOMPLETE", f"The TAMS credentials have no usable {exc.field}"
        ) from None


def open_store(
    platform: Platform,
    connector: Mapping[str, Any],
    *,
    write: bool,
    secrets: Any = None,
    register: Callable[[str], None] | None = None,
    client_factory: Callable[[TamsHttpClientConfig], Any] = TamsHttpClient,
    clock: Callable[[], float] = time.monotonic,
) -> Store:
    """A client for the connector's read integration, or with ``write`` its write one.

    A write integration must reach the read integration's store and hold read, write and
    delete without admin (``WRITE_INTEGRATION_INVALID`` otherwise, step 5).
    """
    settings = connector_settings(connector)
    read_id = str(settings.get("integrationId") or "").strip()
    if not read_id:
        raise StoreAccessError("CONNECTOR_MISCONFIGURED", "The connector names no integration")
    write_id = str(settings.get("writeIntegrationId") or "").strip()
    if write and not write_id:
        raise StoreAccessError(
            "WRITE_INTEGRATION_MISSING",
            "The connector names no write integration for derived assets' own sources",
        )
    key = (platform.connector_id, write_id if write else read_id, "write" if write else "read")
    cached = _STORES.get(key)
    if cached is not None and clock() < cached[0]:
        return cached[1]
    if secrets is None:
        import boto3  # only when a store is actually opened

        secrets = boto3.client("secretsmanager")
    read_config = _secret_config(platform, read_id, secrets=secrets, register=register)
    config = read_config
    if write:
        config = _secret_config(platform, write_id, secrets=secrets, register=register)
        problem = write_credential_problem(config, read_endpoint=read_config.endpoint)
        if problem is not None:
            raise StoreAccessError(
                "WRITE_INTEGRATION_INVALID",
                f"The write integration cannot write derived sources ({problem.kind})",
            )
    store = Store(
        client=client_factory(config),
        endpoint=config.endpoint,
        host=store_host(config.endpoint),
        integration_id=write_id if write else read_id,
    )
    _STORES[key] = (clock() + STORE_CACHE_SECONDS, store)
    return store


# ------------------------------------------------------------------ batch rule


def append_batch_segments(value: Any) -> int:
    """``appendBatchSegments`` as configured, or a :class:`ValueError` naming the bound."""
    if value is None or value == "":
        return DEFAULT_APPEND_BATCH_SEGMENTS
    if isinstance(value, bool):
        raise ValueError("appendBatchSegments must be a whole number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("appendBatchSegments must be a whole number") from None
    low, high = APPEND_BATCH_SEGMENTS
    if not number.is_integer() or not low <= number <= high:
        raise ValueError(f"appendBatchSegments must be a whole number from {low} to {high}")
    return int(number)


def append_due(
    *,
    every: int,
    opened: bool,
    closed: bool,
    previous_head: int | None,
    head: int,
    range_start: int,
    segment_duration_seconds: float | None,
) -> bool:
    """Whether a derived asset's own store Source is appended to on this run.

    ``every`` 1 (the default) is always due, with no arithmetic. Otherwise a run is due
    when the range opened or closed in it, or when the head crossed a batch boundary
    since the stored head ``h0``: ``floor((h - s) / (N*d)) > floor((max(h0, s) - s) /
    (N*d))``. No state is kept: the batch point is derived from the heads, so a
    replayed, superseded or reordered event decides the same. A source without a known
    segment duration cannot be counted in segments, so every run is due for it.
    """
    if every <= 1 or opened or closed:
        return True
    if not segment_duration_seconds or segment_duration_seconds <= 0:
        return True
    step = every * round(segment_duration_seconds * NANOS)
    before = range_start if previous_head is None else max(previous_head, range_start)
    return (max(head, range_start) - range_start) // step > (before - range_start) // step


# --------------------------------------------------------------- origin rendition


@dataclass(frozen=True)
class OriginRendition:
    """The rendition a derived asset mirrors: its root Flow, every Flow it lists and
    the media-bearing ones (its components)."""

    external_id: str
    root_flow_id: str
    flow_ids: tuple[str, ...]
    media_flow_ids: tuple[str, ...]


def _get(item: Mapping[str, Any], snake: str, camel: str) -> Any:
    value = item.get(snake)
    return item.get(camel) if value is None else value


def _entries(technical: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    out: list[Mapping[str, Any]] = []
    video = technical.get("video")
    if isinstance(video, Mapping):
        out.append(video)
    for name in ("audio", "text"):
        out.extend(e for e in technical.get(name) or [] if isinstance(e, Mapping))
    return out


def _origin(
    *, external_id: str, root: str, components: Iterable[str], technical: Mapping[str, Any]
) -> OriginRendition:
    media = tuple(dict.fromkeys(c for c in components if c))
    tracks = [str(_get(e, "track_id", "trackId") or "") for e in _entries(technical)]
    flows = tuple(dict.fromkeys([*media, *(t for t in tracks if t), root]))
    return OriginRendition(
        external_id=external_id, root_flow_id=root, flow_ids=flows, media_flow_ids=media
    )


def origin_from_asset(asset: Mapping[str, Any], external_id: str) -> OriginRendition | None:
    """The rendition ``external_id`` of a source asset's read (``GET /assets/{id}``)."""
    for rep in asset.get("representations") or []:
        if not isinstance(rep, Mapping) or rep.get("status") == "removed":
            continue
        rendition = _get(rep, "source_rendition", "sourceRendition")
        if not isinstance(rendition, Mapping):
            continue
        if str(_get(rendition, "external_id", "externalId") or "") != external_id:
            continue
        components = []
        for component in rep.get("components") or []:
            block = _get(component, "source_rendition", "sourceRendition") or {}
            components.append(str(_get(block, "external_id", "externalId") or ""))
        root = str(_get(rendition, "playback_ref", "playbackRef") or external_id)
        technical = rep.get("technical") if isinstance(rep.get("technical"), Mapping) else {}
        return _origin(
            external_id=external_id, root=root, components=components, technical=technical
        )
    return None


def origin_from_snapshot(
    renditions: Iterable[Mapping[str, Any]], external_id: str
) -> OriginRendition | None:
    """The rendition ``external_id`` of a snapshot read's ``renditions``."""
    for wire in renditions:
        if str(wire.get("external_id") or "") != external_id:
            continue
        components = [str(c.get("external_id") or "") for c in wire.get("components") or []]
        technical = wire.get("technical") if isinstance(wire.get("technical"), Mapping) else {}
        return _origin(
            external_id=external_id,
            root=str(wire.get("playback_ref") or external_id),
            components=components,
            technical=technical,
        )
    return None


def ns(value: Any, name: str) -> int:
    """A nanosecond count from its decimal string (or int); :class:`ValueError` names it."""
    if isinstance(value, bool):
        raise ValueError(f"{name} is not a nanosecond count")
    try:
        out = int(str(value))
    except (TypeError, ValueError):
        raise ValueError(f"{name} is not a nanosecond count") from None
    if out < 0:
        raise ValueError(f"{name} is negative")
    return out


def optional_ns(value: Any, name: str) -> int | None:
    return None if value in (None, "") else ns(value, name)


def segment_duration_ns(definition: Any, *, fallback_span_ns: int | None) -> int | None:
    """A Flow's declared ``segment_duration`` in nanoseconds, else an observed span
    (connector's ``segment_duration_ns``)."""
    declared = getattr(definition, "segment_duration", None) if definition is not None else None
    if isinstance(declared, Mapping):
        try:
            numerator = int(declared["numerator"])
            denominator = int(declared.get("denominator", 1) or 1)
            if numerator > 0 and denominator > 0:
                return (numerator * NANOS) // denominator
        except (KeyError, TypeError, ValueError):
            pass
    if fallback_span_ns and fallback_span_ns > 0:
        return fallback_span_ns
    return None


@dataclass(frozen=True)
class StoreFailure:
    """A store or credential failure without URLs or secrets: its code, a message and
    whether a later attempt may succeed."""

    code: str
    message: str
    retryable: bool


def store_failure(exc: BaseException) -> StoreFailure | None:
    """``exc`` as a :class:`StoreFailure`, or ``None`` when it is not a store failure."""
    if isinstance(exc, TamsAuthenticationError | HttpUnauthorizedError):
        return StoreFailure(
            "STORE_AUTH_FAILED", "The store refused the integration's credentials", False
        )
    if isinstance(exc, HttpTimeoutError | HttpNetworkError):
        return StoreFailure("STORE_UNAVAILABLE", "The store did not answer", True)
    if isinstance(exc, HttpNotFoundError):
        return StoreFailure("STORE_NOT_FOUND", "The store has no such resource", False)
    if isinstance(exc, HttpClientError):
        status = getattr(exc, "upstream_status_code", None)
        retryable = status is None or status == 429 or int(status) >= 500
        return StoreFailure(
            "STORE_UNAVAILABLE" if retryable else "STORE_REFUSED",
            f"The store answered {status or 'an error'}",
            retryable,
        )
    if isinstance(exc, TamsResponseError):
        return StoreFailure("STORE_RESPONSE_INVALID", str(exc)[:300], False)
    return None


# --------------------------------------------------------------------- metrics

#: The nodes' metric namespace (EMF; no ``PutMetricData`` grant needed).
METRICS_NAMESPACE = "MediaLake/LiveSourceNodes"
#: Bounded dimension values, so no caller can add a per-source series.
WRITE_FAILURE_KINDS = frozenset({"credentials", "create", "append", "close", "attach", "purge"})
RENDITIONS_SKIPPED_REASONS = frozenset({"limit", "incomplete", "not_found", "no_media"})
#: Why a recovered write-back range was not written this run: ``deferred`` (a transient
#: failure; the next recovery check resumes it) or ``failed`` (a permanent fault).
RECOVERY_UNWRITTEN_OUTCOMES = frozenset({"deferred", "failed"})


def _stdout(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


class NodeMetrics:
    """``DerivedSourceSegmentsAppended``, ``DerivedSourceAppendsSkipped``,
    ``DerivedSourceWriteFailures{Kind}``, ``DerivedSourceRecoveriesUnwritten{Outcome}``
    and ``SourceRenditionsSkipped{Reason}``, one EMF line each, dimensioned by
    ``ConnectorId`` (and the one bounded value)."""

    def __init__(
        self,
        connector_id: str,
        *,
        write: Callable[[str], None] = _stdout,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.connector_id = connector_id
        self._write = write
        self._clock = clock

    def segments_appended(self, count: int) -> None:
        if count > 0:
            self._emit("DerivedSourceSegmentsAppended", count)

    def appends_skipped(self, count: int) -> None:
        if count > 0:
            self._emit("DerivedSourceAppendsSkipped", count)

    def write_failure(self, kind: str) -> None:
        if kind in WRITE_FAILURE_KINDS:
            self._emit("DerivedSourceWriteFailures", 1, Kind=kind)

    def recovery_unwritten(self, outcome: str) -> None:
        if outcome in RECOVERY_UNWRITTEN_OUTCOMES:
            self._emit("DerivedSourceRecoveriesUnwritten", 1, Outcome=outcome)

    def renditions_skipped(self, reason: str) -> None:
        if reason in RENDITIONS_SKIPPED_REASONS:
            self._emit("SourceRenditionsSkipped", 1, Reason=reason)

    def _emit(self, name: str, value: float, **dimensions: str) -> None:
        document = {
            "_aws": {
                "Timestamp": int(self._clock() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": METRICS_NAMESPACE,
                        "Dimensions": [["ConnectorId", *dimensions]],
                        "Metrics": [{"Name": name, "Unit": "Count"}],
                    }
                ],
            },
            "ConnectorId": self.connector_id,
            **dimensions,
            name: value,
        }
        try:
            self._write(json.dumps(document, separators=(",", ":")))
        except Exception:
            return


__all__ = [
    "APPEND_BATCH_SEGMENTS",
    "CLOCK",
    "DEFAULT_APPEND_BATCH_SEGMENTS",
    "LIVE_SOURCE_NODE",
    "METRICS_NAMESPACE",
    "PROVIDER",
    "RECOVERY_UNWRITTEN_OUTCOMES",
    "SOURCE_SERVICE_HEADER",
    "NodeMetrics",
    "OriginRendition",
    "Platform",
    "PlatformCallError",
    "Store",
    "StoreAccessError",
    "StoreFailure",
    "append_batch_segments",
    "append_due",
    "clear_store_cache",
    "connector_settings",
    "deployment_name",
    "ns",
    "open_store",
    "optional_ns",
    "origin_from_asset",
    "origin_from_snapshot",
    "rendition_refresh_seconds",
    "segment_duration_ns",
    "store_failure",
]

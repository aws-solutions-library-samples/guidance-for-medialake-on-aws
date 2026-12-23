"""An in-memory Media Lake platform for the TAMS pipeline nodes' tests.

It answers the routes :class:`shared_utilities.tams.nodes.Platform` calls with the rules
the real routes apply that the nodes depend on, and records every call:

* ``PUT /assets/{id}/media-timeline``: the head never moves back, the start never moves
  later, a complete timeline is not reopened at or before its end (each a
  ``409 MEDIA_TIMELINE_CONFLICT``); ``availableFrom`` only moves later, clamped to the
  head; settings are kept once set;
* ``POST /assets`` ``derivedFrom``: idempotent on ``(source, ruleId, range.start)``
  (``new_asset`` then ``no_op``), the origin rendition written once; with a
  ``storageLocation`` the attach (``sourceRenditions`` appears, ``sourceRef`` moves);
* ``PUT /assets/{id}/source-renditions``: the older ``observed_at`` is refused
  (``409 SOURCE_RENDITIONS_STALE``); an identical snapshot answers ``changed: false``;
* ``GET /assets/{id}`` serves ``derivedRanges`` of a source asset from its mints.

Not a model of the platform: only what the nodes' behaviour is tested against.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit

CONFLICT = "MEDIA_TIMELINE_CONFLICT"
STALE = "SOURCE_RENDITIONS_STALE"


@dataclass
class FakeResponse:
    status_code: int
    body: dict[str, Any]

    @property
    def content(self) -> bytes:
        return json.dumps(self.body).encode()

    def json(self) -> dict[str, Any]:
        return deepcopy(self.body)


def _ok(data: Mapping[str, Any], status: int = 200) -> FakeResponse:
    return FakeResponse(status, {"data": dict(data)})


def _error(status: int, code: str, message: str = "") -> FakeResponse:
    return FakeResponse(status, {"error": {"code": code, "message": message or code}})


@dataclass
class PlatformCall:
    method: str
    path: str
    body: dict[str, Any] | None
    headers: dict[str, str]


@dataclass
class FakeSecrets:
    """Secrets Manager's ``get_secret_value`` over ``{arn: secret dict}``."""

    values: dict[str, dict[str, Any]] = field(default_factory=dict)
    reads: list[str] = field(default_factory=list)

    def get_secret_value(self, *, SecretId: str, VersionStage: str = "AWSCURRENT") -> dict:  # noqa: N803
        self.reads.append(SecretId)
        return {"SecretString": json.dumps(self.values[SecretId])}


class FakePlatformHttp:
    """``ctx.http`` for the TAMS nodes: ``get``/``post``/``put`` against the fake routes."""

    def __init__(self, *, base_url: str = "https://api.example.test/v1") -> None:
        self.base_url = base_url
        self.assets: dict[str, dict[str, Any]] = {}
        self.connectors: dict[str, dict[str, Any]] = {}
        #: ``{(connector_id, source_ref): sources-route entry}``.
        self.sources: dict[tuple[str, str], dict[str, Any]] = {}
        self.integrations: dict[str, dict[str, Any]] = {}
        #: ``{(source_asset_id, rule_id, start): derived asset id}``.
        self.mints: dict[tuple[str, str, str], str] = {}
        self.scopes: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[PlatformCall] = []
        #: ``{(METHOD, path prefix): status or (status, code)}`` answered instead of the
        #: route, once each.
        self.fail_next: dict[tuple[str, str], int | tuple[int, str]] = {}
        #: Called with ``(method, path)`` before each call is routed (a concurrent writer).
        self.before: Any = None
        self._next_id = 0

    # -- seeding ------------------------------------------------------------------

    def add_connector(self, connector_id: str, config: Mapping[str, Any]) -> None:
        self.connectors[connector_id] = {
            "connectorId": connector_id,
            "connectorType": "tams",
            "config": dict(config),
        }

    def add_source(self, connector_id: str, source_ref: str, **entry: Any) -> None:
        self.sources[(connector_id, source_ref)] = {"sourceRef": source_ref, **entry}

    def add_asset(self, asset_id: str, **fields: Any) -> dict[str, Any]:
        asset = {"assetId": asset_id, **fields}
        self.assets[asset_id] = asset
        return asset

    # -- transport ----------------------------------------------------------------

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._route("GET", url, kwargs)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._route("POST", url, kwargs)

    def put(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._route("PUT", url, kwargs)

    def calls_to(self, method: str, prefix: str) -> list[PlatformCall]:
        return [c for c in self.calls if c.method == method and c.path.startswith(prefix)]

    def _route(self, method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
        path = urlsplit(url).path
        base = urlsplit(self.base_url).path.rstrip("/")
        path = path[len(base) :] if path.startswith(base) else path
        body = kwargs.get("json")
        self.calls.append(
            PlatformCall(method, path, deepcopy(body), dict(kwargs.get("headers") or {}))
        )
        if self.before is not None:
            self.before(method, path)
        for (fail_method, prefix), answer in list(self.fail_next.items()):
            if fail_method == method and path.startswith(prefix):
                del self.fail_next[(fail_method, prefix)]
                status, code = answer if isinstance(answer, tuple) else (answer, "")
                return _error(status, code or f"HTTP_{status}")
        parts = [unquote(p) for p in path.strip("/").split("/")]
        if parts[0] == "assets":
            return self._assets(method, parts[1:], body or {})
        if parts[0] == "connectors":
            return self._connectors(method, parts[1:], body or {})
        if parts[0] == "integrations" and len(parts) == 3 and parts[2] == "resolve":
            found = self.integrations.get(parts[1])
            return _ok(found) if found else _error(404, "INTEGRATION_NOT_FOUND")
        return _error(404, "NOT_FOUND")

    # -- assets -------------------------------------------------------------------

    def _assets(self, method: str, parts: list[str], body: dict[str, Any]) -> FakeResponse:
        if method == "POST" and not parts:
            return self._register(body)
        asset = self.assets.get(parts[0]) if parts else None
        if asset is None:
            return _error(404, "NOT_FOUND", "asset not found")
        if method == "GET" and len(parts) == 1:
            return _ok(self._asset_read(asset))
        if method == "PUT" and parts[1:] == ["media-timeline"]:
            return self._timeline(asset, body)
        if method == "PUT" and parts[1:] == ["source-renditions"]:
            return self._renditions(asset, body)
        return _error(404, "NOT_FOUND")

    def _asset_read(self, asset: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(asset)
        if not asset.get("sourceAssetId") and asset.get("sourceRef"):
            spans: dict[str, list[int]] = {}
            for (source, rule, start), derived_id in self.mints.items():
                if source != asset["assetId"]:
                    continue
                end = int(self.assets[derived_id]["derivation"]["range"]["end"])
                span = spans.setdefault(rule, [int(start), end])
                span[0], span[1] = min(span[0], int(start)), max(span[1], end)
            out["derivedRanges"] = [
                {"ruleId": rule, "from": str(a), "until": str(b)} for rule, (a, b) in spans.items()
            ]
        return out

    def _timeline(self, asset: dict[str, Any], body: dict[str, Any]) -> FakeResponse:
        stored = asset.get("mediaTimeline")
        start, head, end = int(body["start"]), int(body["head"]), body.get("end")
        if stored is not None:
            s_start, s_head, s_end = int(stored["start"]), int(stored["head"]), stored.get("end")
            if head < s_head:
                return _error(409, CONFLICT, "the head never moves back")
            if start > s_start:
                return _error(409, CONFLICT, "the start never moves later")
            if s_end is not None and end is None and head <= int(s_end):
                return _error(409, CONFLICT, "a complete timeline reopens only on a later head")
        merged = dict(stored or {})
        merged.update({"start": str(start), "head": str(head), "end": end})
        available = body.get("availableFrom")
        previous = (stored or {}).get("availableFrom")
        if available is not None:
            value = max(int(available), int(previous or start))
            merged["availableFrom"] = str(min(value, head if end is None else int(end)))
        elif previous is None:
            merged["availableFrom"] = str(start)
        # ``clock`` and ``reportInterval`` follow every write that names them (the
        # assets service keeps the newest); the other two are set once.
        for wire in ("segmentDuration", "windowSeconds", "clock", "reportInterval"):
            if body.get(wire) is not None and (
                wire in ("reportInterval", "clock") or wire not in merged
            ):
                merged[wire] = deepcopy(body[wire])
        asset["mediaTimeline"] = merged
        return _ok({"assetId": asset["assetId"], "mediaTimeline": deepcopy(merged)})

    def _register(self, body: dict[str, Any]) -> FakeResponse:
        derived_from = body.get("derivedFrom") or {}
        source_id = str(derived_from.get("assetId") or "")
        source = self.assets.get(source_id)
        if source is None:
            return _error(404, "SOURCE_ASSET_NOT_FOUND")
        rng = derived_from["range"]
        key = (source_id, str(derived_from["ruleId"]), str(rng["start"]))
        decision = "no_op"
        if key not in self.mints:
            self._next_id += 1
            derived_id = f"derived-{self._next_id}"
            self.mints[key] = derived_id
            origin = derived_from.get("originRendition")
            self.assets[derived_id] = {
                "assetId": derived_id,
                "sourceAssetId": source_id,
                "connectorId": body.get("connectorId"),
                "derivation": {
                    "ruleId": derived_from["ruleId"],
                    "method": derived_from["method"],
                    "range": {"start": str(rng["start"]), "end": str(rng["end"])},
                    "label": derived_from.get("label"),
                    "originRendition": deepcopy(origin) if origin else None,
                },
            }
            decision = "new_asset"
        derived_id = self.mints[key]
        attached = False
        location = body.get("storageLocation")
        if location is not None:
            derived = self.assets[derived_id]
            if derived.get("storageLocation") != location:
                derived["storageLocation"] = deepcopy(location)
                derived["sourceRef"] = location["locator"]["sourceRef"]
                derived["sourceRenditions"] = {"revision": 0, "representationCount": 1}
                attached = True
        return _ok(
            {"assetId": derived_id, "decision": decision, "sourceLocationAttached": attached},
            status=201 if decision == "new_asset" else 200,
        )

    def _renditions(self, asset: dict[str, Any], body: dict[str, Any]) -> FakeResponse:
        stored = asset.get("renditionsBody")
        if stored is not None and str(body["observed_at"]) < str(stored["observed_at"]):
            return _error(409, STALE, "A newer renditions snapshot is already stored")
        changed = stored is None or {k: v for k, v in stored.items() if k != "observed_at"} != {
            k: v for k, v in body.items() if k != "observed_at"
        }
        revision = int((asset.get("sourceRenditions") or {}).get("revision") or 0) + int(changed)
        asset["renditionsBody"] = deepcopy(body)
        asset["sourceRenditions"] = {
            "revision": revision,
            "provider": body.get("provider"),
            "playingExternalId": body.get("playing_external_id"),
            "representationCount": len(body.get("renditions") or []),
        }
        return _ok({"changed": changed, "revision": revision})

    # -- connectors ---------------------------------------------------------------

    def _connectors(self, method: str, parts: list[str], body: dict[str, Any]) -> FakeResponse:
        connector = self.connectors.get(parts[0]) if parts else None
        if connector is None:
            return _error(404, "CONNECTOR_NOT_FOUND")
        if method == "GET" and len(parts) == 1:
            return _ok(connector)
        if method == "GET" and parts[1:] == ["sources"]:
            items = [deepcopy(v) for (c, _), v in self.sources.items() if c == parts[0]]
            return _ok({"items": items})
        if method == "PUT" and len(parts) == 4 and parts[1] == "sources" and parts[3] == "scope":
            if (parts[0], parts[2]) not in self.sources:
                return _error(404, "SOURCE_NOT_WATCHED")
            self.scopes[(parts[0], parts[2])] = deepcopy(body)
            entry = self.sources[(parts[0], parts[2])]
            entry["playingExternalId"] = body["playing_external_id"]
            entry["playingFlowIds"] = list(body["playing_flow_ids"])
            return _ok({"sourceRef": parts[2], "playingExternalId": body["playing_external_id"]})
        return _error(404, "NOT_FOUND")


__all__ = [
    "FakePlatformHttp",
    "FakeResponse",
    "FakeSecrets",
    "PlatformCall",
    "TamsWorld",
    "tams_world",
]


# ------------------------------------------------------------------------- a world

#: A source timeline instant on a 60-second boundary (seconds).
WORLD_T0 = 1_791_564_000
NS = 1_000_000_000
READ_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:ml/t-1/integration/int-read-AbCdEf"
WRITE_ARN = (
    "arn:aws:secretsmanager:us-east-1:000000000000:secret:ml/t-1/integration/int-write-AbCdEf"
)


@dataclass
class TamsWorld:
    """A connector, its store and its watched source, as the nodes find them."""

    platform: FakePlatformHttp
    store: Any
    secrets: FakeSecrets
    connector_id: str
    source_ref: str
    source_asset_id: str
    #: The playing rendition's external id (the muxed root, or the split collector).
    playing_external_id: str
    playing_flow_ids: list[str]
    segment_seconds: int

    def add_segments(self, count: int, *, first: int = 0) -> int:
        """Add ``count`` segments to every playing flow from segment ``first``; the head."""
        from shared_utilities.tams.models import TamsSegment, TamsTimeRange, TamsTimestamp

        for flow_id in self.playing_flow_ids:
            for index in range(first, first + count):
                start = (WORLD_T0 + index * self.segment_seconds) * NS
                self.store.put_segment(
                    TamsSegment(
                        flow_id=flow_id,
                        object_id=f"obj-{flow_id[:8]}-{index}",
                        timerange=TamsTimeRange(
                            start=TamsTimestamp(start),
                            end=TamsTimestamp(start + self.segment_seconds * NS),
                        ),
                        media_url=f"https://objects.example.test/{flow_id[:8]}/{index}",
                    )
                )
        return (WORLD_T0 + (first + count) * self.segment_seconds) * NS


def tams_world(
    *,
    split: bool = False,
    write_back: bool = False,
    every_seconds: int = 60,
    segment_seconds: int = 6,
    write_scopes: str = "tams-api/read tams-api/write tams-api/delete",
    clock: Mapping[str, Any] | None = None,
) -> TamsWorld:
    """A muxed (or split) watched Source, its connector and its source asset (no timeline).

    ``clock`` is the watched source's clock as its connector's worker stamps it. The
    default is a store that stamps Unix time, so derived ranges fall on the world's own
    whole minutes; pass ``{"kind": "epoch_tai"}`` for a standard TAMS store, whose ranges
    start 37 s later on its timeline.
    """
    from shared_utilities.tams.rendition_fixtures import (
        AUDIO,
        AUDIO_PARAMS,
        MULTI,
        VIDEO,
        VIDEO_PARAMS,
        _Store,
    )

    watched = "c0de0000-0000-4000-8000-000000000001"
    root = "c0de0000-0000-4000-8000-0000000000e0"
    video = "c0de0000-0000-4000-8000-0000000000f1"
    audio = "c0de0000-0000-4000-8000-0000000000a1"
    src_v, src_a = (
        "c0de0000-0000-4000-8000-000000000011",
        "c0de0000-0000-4000-8000-000000000012",
    )
    span = (WORLD_T0, WORLD_T0 + 3600)
    # Growing: the store updated the playing flows seconds ago.
    now = datetime.now(UTC) - timedelta(seconds=5)
    store = _Store()
    store.source(watched, collection=(src_v, src_a))
    store.source(src_v, VIDEO)
    store.source(src_a, AUDIO)
    media_root = None if split else span
    store.flow(
        root,
        watched,
        MULTI,
        container="video/mp2t",
        members=(video, audio),
        media=media_root,
        updated=now,
        avg=5_000_000,
        segment_seconds=None if split else segment_seconds,
    )
    for flow_id, source_id, fmt, codec, params in (
        (video, src_v, VIDEO, "video/h264", VIDEO_PARAMS),
        (audio, src_a, AUDIO, "audio/aac", AUDIO_PARAMS),
    ):
        store.flow(
            flow_id,
            source_id,
            fmt,
            codec=codec,
            container="video/mp2t" if split else None,
            params=params,
            collected_by=(root,),
            media=span if split else None,
            updated=now if split else None,
            avg=4_000_000 if fmt == VIDEO else 128_000,
            segment_seconds=segment_seconds if split else None,
        )
    platform = FakePlatformHttp()
    connector_id = "conn-1"
    platform.add_connector(
        connector_id,
        {
            "integrationId": "int-read",
            "writeIntegrationId": "int-write",
            "createDerivedAssetSources": write_back,
            "ingestMode": "webhook",
        },
    )
    platform.integrations["int-read"] = {"provider": "tams", "secretArn": READ_ARN}
    platform.integrations["int-write"] = {"provider": "tams", "secretArn": WRITE_ARN}
    secret = {
        "endpoint": "https://store.example.test/tams",
        "tokenUrl": "https://auth.example.test/oauth2/token",
        "clientId": "client-id",
    }
    secrets = FakeSecrets(
        {
            READ_ARN: {**secret, "clientSecret": "read-secret-value", "scopes": "tams-api/read"},
            WRITE_ARN: {**secret, "clientSecret": "write-secret-value", "scopes": write_scopes},
        }
    )
    playing = [video, audio] if split else [root]
    platform.add_source(
        connector_id,
        watched,
        assetId="src-asset",
        config={
            "derivationMethod": "interval",
            "derivationEverySeconds": every_seconds,
            "derivationAnchorSeconds": 0,
            "windowSeconds": 60,
        },
        playingExternalId=root,
        playingFlowIds=playing,
        clock=dict(clock) if clock is not None else {"kind": "epoch_utc"},
        **({"writeSince": str(WORLD_T0 * NS)} if write_back else {}),
    )
    platform.add_asset("src-asset", sourceRef=watched, connectorId=connector_id)
    return TamsWorld(
        platform=platform,
        store=store.client(),
        secrets=secrets,
        connector_id=connector_id,
        source_ref=watched,
        source_asset_id="src-asset",
        playing_external_id=root,
        playing_flow_ids=playing,
        segment_seconds=segment_seconds,
    )

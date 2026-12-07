"""Deterministic in-memory implementation of the shared TAMS client contract."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from shared_utilities.http_exceptions import HttpClientError, classify_status_code
from shared_utilities.tams.models import (
    TamsDeleteRequest,
    TamsDeleteRequestStatus,
    TamsFlow,
    TamsFlowDefinition,
    TamsSegment,
    TamsSegmentPostFailure,
    TamsSegmentRef,
    TamsSegmentRefPage,
    TamsSource,
    TamsSourcePage,
    TamsTagValue,
    TamsTimeRange,
    TamsTimestamp,
    TamsWebhook,
    TamsWebhookConfig,
    TamsWebhookError,
    TamsWebhookEvent,
    TamsWebhookStatus,
    webhook_update_config,
)


@dataclass(frozen=True, slots=True)
class TamsCall:
    """Observable fake-client call without credentials or tokens."""

    operation: str
    resource_id: str | None = None
    timerange: TamsTimeRange | None = None


def _definition_of(
    flow: TamsFlow, previous: TamsFlowDefinition | None = None
) -> TamsFlowDefinition:
    """The by-id read of ``flow``; what only a definition carries is kept from ``previous``."""
    return TamsFlowDefinition(
        id=flow.id,
        source_id=flow.source_id,
        format=flow.format,
        label=flow.label,
        codec=flow.codec,
        container=flow.container,
        essence_parameters=flow.essence_parameters,
        tags=flow.tags,
        avg_bit_rate=previous.avg_bit_rate if previous else None,
        max_bit_rate=previous.max_bit_rate if previous else None,
        segment_duration=previous.segment_duration if previous else None,
        flow_collection=flow.flow_collection,
        collected_by=flow.collected_by,
        segments_updated=flow.segments_updated,
        created=flow.created,
        timerange=previous.timerange if previous else None,
    )


def _store_error(status: int, message: str) -> HttpClientError:
    """The exception :class:`TamsHttpClient` raises for the same store answer."""
    return classify_status_code(status, message=message, service_name="tams-api")


def _json_tags(tags: Mapping[str, object]) -> dict[str, object]:
    return {key: list(value) if isinstance(value, tuple) else value for key, value in tags.items()}


def _key_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _webhook_document(config: TamsWebhookConfig) -> dict[str, Any]:
    """The JSON body a webhook ``POST`` or ``PUT`` carries for ``config`` (no key)."""
    document: dict[str, Any] = {
        "url": config.url,
        "events": [event.value for event in config.events],
        "status": config.status.value,
        "tags": _json_tags(config.tags),
    }
    optional = {
        "source_ids": config.source_ids,
        "flow_ids": config.flow_ids,
        "source_collected_by_ids": config.source_collected_by_ids,
        "flow_collected_by_ids": config.flow_collected_by_ids,
        "accept_get_urls": config.accept_get_urls,
        "accept_storage_ids": config.accept_storage_ids,
        "presigned": config.presigned,
        "verbose_storage": config.verbose_storage,
        "include_object_timerange": config.include_object_timerange,
        "api_key_name": config.api_key_name,
    }
    for key, value in optional.items():
        if value is not None:
            document[key] = list(value) if isinstance(value, tuple) else value
    return document


def _optional_ids(document: Mapping[str, Any], key: str) -> tuple[str, ...] | None:
    value = document.get(key)
    return tuple(value) if value is not None else None


def _webhook_config_of(document: Mapping[str, Any]) -> TamsWebhookConfig:
    """A ``PUT`` body as the store keeps it: what is omitted takes its default."""
    return TamsWebhookConfig(
        url=document["url"],
        events=tuple(document["events"]),
        source_ids=_optional_ids(document, "source_ids"),
        flow_ids=_optional_ids(document, "flow_ids"),
        source_collected_by_ids=_optional_ids(document, "source_collected_by_ids"),
        flow_collected_by_ids=_optional_ids(document, "flow_collected_by_ids"),
        accept_get_urls=_optional_ids(document, "accept_get_urls"),
        accept_storage_ids=_optional_ids(document, "accept_storage_ids"),
        presigned=document.get("presigned"),
        verbose_storage=document.get("verbose_storage"),
        include_object_timerange=document.get("include_object_timerange"),
        api_key_name=document.get("api_key_name"),
        status=document.get("status", TamsWebhookStatus.CREATED),
        tags=dict(document.get("tags") or {}),
    )


def _document_of(definition: TamsFlowDefinition) -> dict[str, Any]:
    """The raw ``GET /flows/{id}`` JSON for a Flow seeded as a model."""
    document: dict[str, Any] = {
        "id": definition.id,
        "source_id": definition.source_id,
        "format": definition.format,
        "tags": _json_tags(definition.tags),
    }
    optional = {
        "label": definition.label,
        "description": definition.description,
        "codec": definition.codec,
        "container": definition.container,
        "avg_bit_rate": definition.avg_bit_rate,
        "max_bit_rate": definition.max_bit_rate,
    }
    document.update({key: value for key, value in optional.items() if value is not None})
    if definition.essence_parameters:
        document["essence_parameters"] = deepcopy(dict(definition.essence_parameters))
    if definition.segment_duration is not None:
        document["segment_duration"] = dict(definition.segment_duration)
    if definition.flow_collection:
        document["flow_collection"] = [dict(member) for member in definition.flow_collection]
    if definition.collected_by:
        document["collected_by"] = list(definition.collected_by)
    return document


#: Formats whose Flows the store refuses without ``codec`` and ``essence_parameters``.
_ESSENCE_FORMATS = frozenset({"urn:x-nmos:format:video", "urn:x-nmos:format:audio"})


class FakeTamsClient:
    """In-memory TAMS client for connector, media, and analysis tests.

    ``flow_definitions`` overrides the by-id read of a Flow (``get_flow``) — what a test
    needs for a declared ``segment_duration`` or bit rates. Every other Flow's by-id
    read is derived from its list shape.
    """

    def __init__(
        self,
        *,
        sources: Iterable[TamsSource] = (),
        flows: Iterable[TamsFlow] = (),
        segments: Iterable[TamsSegment] = (),
        webhooks: Iterable[TamsWebhook] = (),
        flow_definitions: Iterable[TamsFlowDefinition] = (),
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._sources = {source.id: source for source in sources}
        self._flows = {flow.id: flow for flow in flows}
        self._flow_definitions = {flow.id: _definition_of(flow) for flow in self._flows.values()}
        for definition in flow_definitions:
            self._flow_definitions[definition.id] = definition
        self._segments: dict[str, list[TamsSegment]] = {}
        for segment in segments:
            self._segments.setdefault(segment.flow_id, []).append(segment)
        self._webhooks = {webhook.id: webhook for webhook in webhooks}
        # SHA-256 digests of the keys the store holds, never the keys themselves.
        self._webhook_key_digests: dict[str, str] = {}
        self._id_factory = id_factory or (lambda: str(uuid4()))
        self._calls: list[TamsCall] = []
        # Store-write state (the AWS sample's rules): raw Flow documents
        # written through ``put_flow``, read-only Flows, and asynchronous deletes.
        self._flow_documents: dict[str, dict[str, Any]] = {}
        self._read_only_flows: set[str] = set()
        self._delete_requests: dict[str, TamsDeleteRequest] = {}
        #: Status answered for every write when set (403 forbidden, 405 read-only store).
        self.refuse_writes_with: int | None = None

    @property
    def calls(self) -> tuple[TamsCall, ...]:
        """Return an immutable call history."""
        return tuple(self._calls)

    def list_sources(self) -> tuple[TamsSource, ...]:
        self._calls.append(TamsCall("list_sources"))
        return tuple(self._sources.values())

    def list_sources_page(
        self,
        *,
        limit: int = 300,
        page: str | None = None,
        label: str | None = None,
    ) -> TamsSourcePage:
        """Pages of ``limit`` Sources in insertion order; the page key is an offset."""
        self._calls.append(TamsCall("list_sources_page", resource_id=page))
        if not 1 <= limit <= 300:
            raise ValueError("limit must be between 1 and 300")
        matching = [s for s in self._sources.values() if label is None or s.label == label]
        offset = int(page) if page else 0
        items = tuple(matching[offset : offset + limit])
        following = offset + limit
        return TamsSourcePage(
            items=items, next_page=str(following) if following < len(matching) else None
        )

    def get_source(self, source_id: str) -> TamsSource | None:
        self._calls.append(TamsCall("get_source", resource_id=source_id))
        return self._sources.get(source_id)

    def list_flows(
        self,
        *,
        source_id: str | None = None,
        collected_by_ids: tuple[str, ...] | None = None,
    ) -> tuple[TamsFlow, ...]:
        if (source_id is None) == (collected_by_ids is None):
            raise ValueError("list_flows requires exactly one of source_id or collected_by_ids")
        if source_id is not None:
            self._calls.append(TamsCall("list_flows", resource_id=source_id))
            return tuple(flow for flow in self._flows.values() if flow.source_id == source_id)
        assert collected_by_ids is not None
        parents = set(collected_by_ids)
        self._calls.append(TamsCall("list_flows", resource_id=",".join(collected_by_ids)))
        return tuple(
            flow for flow in self._flows.values() if parents.intersection(flow.collected_by)
        )

    def get_flow_collection(self, flow_id: str) -> tuple[str, ...]:
        self._calls.append(TamsCall("get_flow_collection", resource_id=flow_id))
        definition = self._flow_definitions.get(flow_id)
        if definition is not None and definition.flow_collection:
            return definition.collected_flow_ids
        return tuple(flow.id for flow in self._flows.values() if flow_id in flow.collected_by)

    def get_flow(
        self, flow_id: str, *, include_timerange: bool = False
    ) -> TamsFlowDefinition | None:
        self._calls.append(TamsCall("get_flow", resource_id=flow_id))
        definition = self._flow_definitions.get(flow_id)
        if definition is None:
            return None
        if not include_timerange:
            return replace(definition, timerange=None)
        if definition.timerange is not None:
            return definition
        return replace(definition, timerange=self._segments_span(flow_id))

    def list_flow_definitions(self, *, source_id: str) -> tuple[TamsFlowDefinition, ...]:
        """The by-id reads of a Source's Flows, as one list request (no ``timerange``)."""
        self._calls.append(TamsCall("list_flow_definitions", resource_id=source_id))
        return tuple(
            replace(self._flow_definitions[flow.id], timerange=None)
            for flow in self._flows.values()
            if flow.source_id == source_id and flow.id in self._flow_definitions
        )

    def _segments_span(self, flow_id: str) -> TamsTimeRange:
        """The span of a Flow's segments, as the store's ``timerange`` (never when none)."""
        segments = self._segments.get(flow_id, ())
        if not segments:
            return TamsTimeRange.never()
        return TamsTimeRange(
            start=min(segment.timerange.start for segment in segments),
            end=max(segment.timerange.end for segment in segments),
        )

    def get_segments(
        self,
        flow_id: str,
        *,
        timerange: TamsTimeRange,
        reverse_order: bool = False,
    ) -> tuple[TamsSegment, ...]:
        self._calls.append(TamsCall("get_segments", resource_id=flow_id, timerange=timerange))
        matching = [
            segment
            for segment in self._segments.get(flow_id, ())
            if segment.timerange.overlaps(timerange)
        ]
        matching.sort(key=lambda segment: segment.timerange.start, reverse=reverse_order)
        return tuple(matching)

    def get_latest_segment(self, flow_id: str) -> TamsSegment | None:
        self._calls.append(TamsCall("get_latest_segment", resource_id=flow_id))
        segments = self._segments.get(flow_id, ())
        return max(segments, key=lambda segment: segment.timerange.start) if segments else None

    def get_first_segment(self, flow_id: str) -> TamsSegment | None:
        self._calls.append(TamsCall("get_first_segment", resource_id=flow_id))
        segments = self._segments.get(flow_id, ())
        return min(segments, key=lambda segment: segment.timerange.start) if segments else None

    def list_webhooks(self) -> tuple[TamsWebhook, ...]:
        self._calls.append(TamsCall("list_webhooks"))
        return tuple(self._webhooks.values())

    def get_webhook(self, webhook_id: str) -> TamsWebhook | None:
        self._calls.append(TamsCall("get_webhook", resource_id=webhook_id))
        return self._webhooks.get(webhook_id)

    def create_webhook(
        self,
        config: TamsWebhookConfig,
        *,
        api_key_value: str | None = None,
    ) -> TamsWebhook:
        self._refuse_if_configured()
        webhook = TamsWebhook(
            id=self._id_factory(),
            config=config,
            status=config.status,
        )
        self._webhooks[webhook.id] = webhook
        self._set_webhook_key(webhook.id, api_key_value)
        self._calls.append(TamsCall("create_webhook", resource_id=webhook.id))
        return webhook

    def update_webhook(
        self,
        webhook_id: str,
        config: TamsWebhookConfig,
        *,
        api_key_value: str,
        tags: Mapping[str, TamsTagValue],
    ) -> TamsWebhook:
        config = webhook_update_config(config, api_key_value=api_key_value, tags=tags)
        document = _webhook_document(config)
        document["api_key_value"] = api_key_value
        return self.put_webhook_document(webhook_id, document)

    def put_webhook_document(self, webhook_id: str, document: Mapping[str, Any]) -> TamsWebhook:
        """The raw ``PUT /service/webhooks/{id}`` under the sample's rules.

        For tests that send what the typed path never sends. Every omitted property
        takes its default and every omitted tag is dropped, so a body without
        ``api_key_value`` removes the key and a body without ``tags`` removes the tags;
        ``error`` cannot go straight to ``disabled``; ``created`` re-enables an
        ``error`` or ``disabled`` webhook and clears its error.
        """
        self._calls.append(TamsCall("update_webhook", resource_id=webhook_id))
        self._refuse_if_configured()
        current = self._webhooks.get(webhook_id)
        if current is None:
            raise _store_error(404, "webhook not found")
        try:
            config = _webhook_config_of(document)
        except (KeyError, TypeError, ValueError) as exc:
            raise _store_error(400, "invalid webhook") from exc
        if current.status is TamsWebhookStatus.ERROR and config.status is (
            TamsWebhookStatus.DISABLED
        ):
            raise _store_error(400, "a webhook in error cannot be disabled")
        webhook = TamsWebhook(id=webhook_id, config=config, status=config.status)
        self._webhooks[webhook_id] = webhook
        self._set_webhook_key(webhook_id, document.get("api_key_value"))
        return webhook

    def delete_webhook(self, webhook_id: str) -> None:
        self._calls.append(TamsCall("delete_webhook", resource_id=webhook_id))
        if webhook_id not in self._webhooks:
            raise _store_error(404, "webhook not found")
        del self._webhooks[webhook_id]
        self._webhook_key_digests.pop(webhook_id, None)

    def set_webhook_status(
        self,
        webhook_id: str,
        status: TamsWebhookStatus | str,
        *,
        error: TamsWebhookError | None = None,
    ) -> None:
        """Move one webhook as the store does on its own (``started`` after a delivery,
        ``error`` after a failed one) in test state."""
        current = self._webhooks[webhook_id]
        self._webhooks[webhook_id] = TamsWebhook(
            id=webhook_id, config=current.config, status=TamsWebhookStatus(status), error=error
        )

    def webhook_key_matches(self, webhook_id: str, api_key_value: str) -> bool:
        """Whether the store holds ``api_key_value`` for one webhook. Only a digest is
        kept, so the key itself never appears in the fake's state or ``repr``."""
        digest = self._webhook_key_digests.get(webhook_id)
        return digest is not None and hmac.compare_digest(digest, _key_digest(api_key_value))

    def webhook_has_key(self, webhook_id: str) -> bool:
        """Whether the store holds any key for one webhook."""
        return webhook_id in self._webhook_key_digests

    def matching_webhooks(
        self,
        event_type: TamsWebhookEvent | str,
        *,
        flow_id: str | None = None,
        source_id: str | None = None,
        flow_collected_by_ids: Iterable[str] = (),
        source_collected_by_ids: Iterable[str] = (),
    ) -> tuple[TamsWebhook, ...]:
        """The webhooks the store would deliver one event to (``neptune.py:980-1012``).

        Only ``created`` or ``started`` webhooks receive events. For each resource the
        event carries, the webhook's filter for that type must be unset or name it; a
        webhook with a collected-by filter never receives an event that carries no
        collected-by resource of that type.
        """
        event = TamsWebhookEvent(event_type)
        flows_by = frozenset(flow_collected_by_ids)
        sources_by = frozenset(source_collected_by_ids)

        def receives(webhook: TamsWebhook) -> bool:
            config = webhook.config
            if webhook.status not in {TamsWebhookStatus.CREATED, TamsWebhookStatus.STARTED}:
                return False
            if event not in config.events:
                return False
            if (
                flow_id is not None
                and config.flow_ids is not None
                and flow_id not in config.flow_ids
            ):
                return False
            if (
                source_id is not None
                and config.source_ids is not None
                and source_id not in config.source_ids
            ):
                return False
            for wanted, carried in (
                (config.flow_collected_by_ids, flows_by),
                (config.source_collected_by_ids, sources_by),
            ):
                if wanted is not None and not carried.intersection(wanted):
                    return False
            return True

        return tuple(webhook for webhook in self._webhooks.values() if receives(webhook))

    def _set_webhook_key(self, webhook_id: str, api_key_value: object) -> None:
        if isinstance(api_key_value, str) and api_key_value:
            self._webhook_key_digests[webhook_id] = _key_digest(api_key_value)
        else:
            self._webhook_key_digests.pop(webhook_id, None)

    def put_source(self, source: TamsSource) -> None:
        """Add or replace a Source in test state."""
        self._sources[source.id] = source

    def put_flow(self, flow: TamsFlow | Mapping[str, Any]) -> bool | None:
        """Seed a Flow model in test state, or write a Flow document as the store would.

        A :class:`TamsFlow` is test state: added or replaced, definition-only fields
        kept, nothing validated, ``None`` returned. A mapping is ``PUT /flows/{id}``
        under the sample's rules and returns whether the Flow was created.
        """
        if isinstance(flow, TamsFlow):
            self._flows[flow.id] = flow
            self._flow_definitions[flow.id] = _definition_of(
                flow, self._flow_definitions.get(flow.id)
            )
            return None
        return self._write_flow(flow)

    def mark_flow_read_only(self, flow_id: str) -> None:
        """Make one Flow refuse writes (``read_only: true``) in test state."""
        self._read_only_flows.add(flow_id)

    def complete_delete_requests(self) -> None:
        """Run every pending delete request, as the store's queue worker would."""
        for request_id, request in list(self._delete_requests.items()):
            if request.status is TamsDeleteRequestStatus.DONE:
                continue
            self._segments.pop(request.flow_id, None)
            self._drop_flow(request.flow_id)
            self._delete_requests[request_id] = replace(
                request, status=TamsDeleteRequestStatus.DONE
            )

    def referenced_by_flows(self, object_id: str) -> tuple[str, ...]:
        """The Flows whose segments reference one object (``GET /objects/{id}``)."""
        return tuple(
            flow_id
            for flow_id, segments in self._segments.items()
            if any(segment.object_id == object_id for segment in segments)
        )

    # -- store writes (TamsWriteClient) ---------------------------------------------

    def get_flow_document(self, flow_id: str) -> Mapping[str, Any] | None:
        self._calls.append(TamsCall("get_flow_document", resource_id=flow_id))
        if flow_id in self._flow_documents:
            return deepcopy(self._flow_documents[flow_id])
        definition = self._flow_definitions.get(flow_id)
        return _document_of(definition) if definition is not None else None

    def get_segment_refs(
        self,
        flow_id: str,
        timerange: TamsTimeRange,
        *,
        page: str | None = None,
        limit: int = 300,
    ) -> TamsSegmentRefPage:
        """Pages of URL-less segment reads in timeline order; the page key is an offset."""
        self._calls.append(TamsCall("get_segment_refs", resource_id=flow_id, timerange=timerange))
        if not 1 <= limit <= 300:
            raise ValueError("limit must be between 1 and 300")
        matching = sorted(
            (s for s in self._segments.get(flow_id, ()) if s.timerange.overlaps(timerange)),
            key=lambda segment: segment.timerange.start,
        )
        offset = int(page) if page else 0
        chosen = matching[offset : offset + limit]
        following = offset + limit
        return TamsSegmentRefPage(
            items=tuple(
                TamsSegmentRef(
                    object_id=segment.object_id,
                    timerange=segment.timerange,
                    ts_offset=segment.ts_offset,
                    last_duration=segment.last_duration,
                    key_frame_count=segment.key_frame_count,
                )
                for segment in chosen
            ),
            next_page=str(following) if following < len(matching) else None,
        )

    def put_flow_tag(self, flow_id: str, name: str, value: str) -> None:
        self._calls.append(TamsCall("put_flow_tag", resource_id=flow_id))
        self._refuse_if_configured()
        if flow_id not in self._flows:
            raise _store_error(404, "flow not found")
        if flow_id in self._read_only_flows:
            raise _store_error(403, "flow is read only")
        flow = self._flows[flow_id]
        tags = {**flow.tags, name: value}
        self._flows[flow_id] = replace(flow, tags=tags)
        self._flow_definitions[flow_id] = replace(self._flow_definitions[flow_id], tags=tags)
        if flow_id in self._flow_documents:
            self._flow_documents[flow_id].setdefault("tags", {})[name] = value

    def put_source_tag(self, source_id: str, name: str, value: str) -> None:
        self._calls.append(TamsCall("put_source_tag", resource_id=source_id))
        self._refuse_if_configured()
        source = self._sources.get(source_id)
        if source is None:
            raise _store_error(404, "source not found")
        self._sources[source_id] = replace(source, tags={**source.tags, name: value})

    def post_segments(
        self, flow_id: str, segments: Sequence[TamsSegmentRef]
    ) -> tuple[TamsSegmentPostFailure, ...]:
        if not segments:
            return ()
        return self.post_segment_documents(flow_id, [segment.to_json() for segment in segments])

    def post_segment_documents(
        self, flow_id: str, documents: Sequence[Mapping[str, Any]]
    ) -> tuple[TamsSegmentPostFailure, ...]:
        """The raw bulk POST, for tests that send what the typed path never sends."""
        self._calls.append(TamsCall("post_segments", resource_id=flow_id))
        self._refuse_if_configured()
        if flow_id not in self._flows:
            raise _store_error(404, "flow not found")
        if flow_id in self._read_only_flows:
            raise _store_error(403, "flow is read only")
        if not self._flows[flow_id].container:
            raise _store_error(400, "flow has no container")
        failures: list[TamsSegmentPostFailure] = []
        for document in documents:
            reason = self._add_segment(flow_id, document)
            if reason is not None:
                failures.append(
                    TamsSegmentPostFailure(
                        object_id=str(document.get("object_id", "")),
                        timerange=str(document.get("timerange", "")),
                        summary=reason,
                    )
                )
        return tuple(failures)

    def delete_flow(self, flow_id: str) -> str | None:
        self._calls.append(TamsCall("delete_flow", resource_id=flow_id))
        self._refuse_if_configured()
        if flow_id not in self._flows:
            return None
        if flow_id in self._read_only_flows:
            raise _store_error(403, "flow is read only")
        if not self._segments.get(flow_id):
            self._drop_flow(flow_id)
            return None
        request_id = str(uuid4())
        self._delete_requests[request_id] = TamsDeleteRequest(
            id=request_id, flow_id=flow_id, status=TamsDeleteRequestStatus.CREATED
        )
        return request_id

    def get_delete_request(self, request_id: str) -> TamsDeleteRequest | None:
        self._calls.append(TamsCall("get_delete_request", resource_id=request_id))
        return self._delete_requests.get(request_id)

    def _refuse_if_configured(self) -> None:
        if self.refuse_writes_with is not None:
            raise _store_error(self.refuse_writes_with, "store refused the write")

    def _write_flow(self, document: Mapping[str, Any]) -> bool:
        self._calls.append(TamsCall("put_flow", resource_id=str(document.get("id"))))
        self._refuse_if_configured()
        try:
            flow_id = str(UUID(str(document["id"])))
            source_id = str(UUID(str(document["source_id"])))
            flow_format = str(document["format"])
        except (KeyError, ValueError) as exc:
            raise _store_error(400, "flow needs id, source_id and format") from exc
        existing = self._flows.get(flow_id)
        if flow_id in self._read_only_flows:
            raise _store_error(403, "flow is read only")
        if existing is not None and existing.format != flow_format:
            raise _store_error(400, "a flow's format cannot change")
        if flow_format in _ESSENCE_FORMATS and not (
            document.get("codec") and document.get("essence_parameters")
        ):
            raise _store_error(400, "video and audio flows need codec and essence_parameters")
        members = list(document.get("flow_collection") or ())
        for member in members:
            member_id = str(member.get("id"))
            if member_id == flow_id or member_id not in self._flows:
                raise _store_error(400, f"flow_collection member {member_id} does not exist")
        source = self._sources.get(source_id)
        if source is not None and source.format != flow_format:
            raise _store_error(400, "flow format differs from its source's")
        tags = dict(document.get("tags") or {})
        if source is None:
            # ``merge_source_flow``: a new Source takes the Flow's label, description, tags.
            self._sources[source_id] = TamsSource(
                id=source_id,
                format=flow_format,
                label=document.get("label"),
                description=document.get("description"),
                tags=tags,
            )
        stored = deepcopy(dict(document))
        stored.pop("collected_by", None)
        previous_members = {
            str(member.get("id"))
            for member in (self._flow_documents.get(flow_id, {}).get("flow_collection") or ())
        }
        collected_by = existing.collected_by if existing is not None else ()
        if collected_by:
            stored["collected_by"] = list(collected_by)
        self._flow_documents[flow_id] = stored
        flow = TamsFlow(
            id=flow_id,
            source_id=source_id,
            format=flow_format,
            label=document.get("label"),
            codec=document.get("codec"),
            container=document.get("container"),
            essence_parameters=document.get("essence_parameters") or {},
            segments_updated=existing.segments_updated if existing is not None else None,
            collected_by=collected_by,
            flow_collection=tuple(dict(member) for member in members),
            tags=tags,
        )
        self._flows[flow_id] = flow
        self._flow_definitions[flow_id] = replace(
            _definition_of(flow),
            description=document.get("description"),
            avg_bit_rate=document.get("avg_bit_rate"),
            max_bit_rate=document.get("max_bit_rate"),
            segment_duration=document.get("segment_duration"),
        )
        member_ids = {str(member.get("id")) for member in members}
        for member_id in previous_members - member_ids:
            self._set_collected_by(member_id, flow_id, present=False)
        for member_id in member_ids:
            self._set_collected_by(member_id, flow_id, present=True)
        if member_ids:
            # The store lists each member Flow's Source in the collector Source's
            # ``source_collection`` (observed for the origin).
            parent = self._sources[source_id]
            self._sources[source_id] = replace(
                parent,
                source_collection=tuple(
                    {"id": self._flows[member_id].source_id}
                    for member_id in sorted(member_ids)
                    if self._flows[member_id].source_id != source_id
                ),
            )
        return existing is None

    def _set_collected_by(self, member_id: str, parent_id: str, *, present: bool) -> None:
        member = self._flows.get(member_id)
        if member is None:
            return
        parents = [value for value in member.collected_by if value != parent_id]
        if present:
            parents.append(parent_id)
        self._flows[member_id] = replace(member, collected_by=tuple(parents))
        self._flow_definitions[member_id] = replace(
            self._flow_definitions[member_id], collected_by=tuple(parents)
        )
        if member_id in self._flow_documents:
            self._flow_documents[member_id]["collected_by"] = parents

    def _add_segment(self, flow_id: str, document: Mapping[str, Any]) -> str | None:
        """Add one posted segment, or return the store's reason for refusing it."""
        object_id = str(document.get("object_id") or "")
        stored = next(
            (
                segment
                for segments in self._segments.values()
                for segment in segments
                if segment.object_id == object_id
            ),
            None,
        )
        if stored is None:
            return f"object id {object_id} does not exist"
        if document.get("get_urls"):
            return "An unused object id is required when supplying get_urls"
        if document.get("object_timerange") is not None:
            return "object_timerange must not be supplied for an existing object"
        try:
            timerange = TamsTimeRange.parse(str(document["timerange"]))
            timerange.validate_segment()
            ts_offset = TamsTimestamp.parse(str(document.get("ts_offset", "0:0")))
        except (KeyError, ValueError):
            return "invalid segment timerange"
        if any(
            existing.timerange.overlaps(timerange) for existing in self._segments.get(flow_id, ())
        ):
            return "Segment timerange MUST NOT overlap any existing segment"
        last_duration = document.get("last_duration")
        self._segments.setdefault(flow_id, []).append(
            TamsSegment(
                flow_id=flow_id,
                object_id=object_id,
                timerange=timerange,
                media_url=stored.media_url,
                ts_offset=ts_offset,
                object_timerange=stored.object_timerange or stored.timerange,
                last_duration=TamsTimestamp.parse(last_duration) if last_duration else None,
                key_frame_count=document.get("key_frame_count"),
            )
        )
        return None

    def _drop_flow(self, flow_id: str) -> None:
        """Delete one Flow, its collection edges, and its Source once no Flow represents it."""
        flow = self._flows.pop(flow_id, None)
        self._flow_definitions.pop(flow_id, None)
        document = self._flow_documents.pop(flow_id, None) or {}
        self._read_only_flows.discard(flow_id)
        if flow is None:
            return
        for member in document.get("flow_collection") or ():
            self._set_collected_by(str(member.get("id")), flow_id, present=False)
        for parent_id in flow.collected_by:
            parent = self._flows.get(parent_id)
            if parent is not None:
                members = tuple(m for m in parent.flow_collection if m["id"] != flow_id)
                self._flows[parent_id] = replace(parent, flow_collection=members)
                self._flow_definitions[parent_id] = replace(
                    self._flow_definitions[parent_id], flow_collection=members
                )
        if not any(other.source_id == flow.source_id for other in self._flows.values()):
            self._sources.pop(flow.source_id, None)

    def put_flow_definition(self, definition: TamsFlowDefinition) -> None:
        """Replace one Flow's by-id read in test state."""
        self._flow_definitions[definition.id] = definition

    def touch_flow(self, flow_id: str, segments_updated: datetime | None) -> None:
        """Move one Flow's ``segments_updated`` (list and by-id shapes alike)."""
        self._flows[flow_id] = replace(self._flows[flow_id], segments_updated=segments_updated)
        self._flow_definitions[flow_id] = replace(
            self._flow_definitions[flow_id], segments_updated=segments_updated
        )

    def put_segment(self, segment: TamsSegment) -> None:
        """Add a Flow Segment in test state."""
        self._segments.setdefault(segment.flow_id, []).append(segment)

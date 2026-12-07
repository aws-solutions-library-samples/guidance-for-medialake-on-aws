"""Consumer-facing TAMS client protocol.

Consumers depend only on this surface, so authentication, pagination, response
headers, and URL-label choices never leak beyond the shared client.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from shared_utilities.tams.models import (
    TamsDeleteRequest,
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
    TamsWebhook,
    TamsWebhookConfig,
)


@runtime_checkable
class TamsClient(Protocol):
    """Operations shared by connector, media, and analysis consumers."""

    def list_sources(self) -> tuple[TamsSource, ...]:
        """Return every Source after exhausting service pagination."""
        ...

    def list_sources_page(
        self,
        *,
        limit: int = 300,
        page: str | None = None,
        label: str | None = None,
    ) -> TamsSourcePage:
        """Return one page of Sources and the store's key for the next page."""
        ...

    def get_source(self, source_id: str) -> TamsSource | None:
        """Return one Source, or ``None`` when it does not exist."""
        ...

    def list_flows(
        self,
        *,
        source_id: str | None = None,
        collected_by_ids: tuple[str, ...] | None = None,
    ) -> tuple[TamsFlow, ...]:
        """Return Flows for one Source or one bounded collection parent set."""
        ...

    def get_flow_collection(self, flow_id: str) -> tuple[str, ...]:
        """Return direct member Flow IDs for one collection Flow."""
        ...

    def get_flow(
        self, flow_id: str, *, include_timerange: bool = False
    ) -> TamsFlowDefinition | None:
        """Return one Flow read by id (segment duration, bit rates), or ``None``.

        ``include_timerange`` asks the store for the Flow's ``timerange`` (one extra key;
        the store computes it from the Flow's segments).
        """
        ...

    def list_flow_definitions(self, *, source_id: str) -> tuple[TamsFlowDefinition, ...]:
        """Every Flow of one Source in full, after exhausting pagination.

        ``GET /flows?source_id=`` returns whole Flow documents (everything ``GET
        /flows/{id}`` returns except ``timerange``; verified against a real store), so a
        caller that needs bit rates or segment durations makes no per-Flow read.
        """
        ...

    def get_segments(
        self,
        flow_id: str,
        *,
        timerange: TamsTimeRange,
        reverse_order: bool = False,
    ) -> tuple[TamsSegment, ...]:
        """Return every Segment overlapping the requested TimeRange."""
        ...

    def get_latest_segment(self, flow_id: str) -> TamsSegment | None:
        """Return the newest Segment without walking the Flow's full history."""
        ...

    def get_first_segment(self, flow_id: str) -> TamsSegment | None:
        """Return the oldest retained Segment without walking the Flow's history."""
        ...

    def list_webhooks(self) -> tuple[TamsWebhook, ...]:
        """Return every registered webhook after exhausting pagination."""
        ...

    def get_webhook(self, webhook_id: str) -> TamsWebhook | None:
        """Return one registered webhook (never its key), or ``None`` when it does not exist."""
        ...

    def create_webhook(
        self,
        config: TamsWebhookConfig,
        *,
        api_key_value: str | None = None,
    ) -> TamsWebhook:
        """Register a webhook without retaining its write-only secret."""
        ...

    def update_webhook(
        self,
        webhook_id: str,
        config: TamsWebhookConfig,
        *,
        api_key_value: str,
        tags: Mapping[str, TamsTagValue],
    ) -> TamsWebhook:
        """Replace a webhook configuration without retaining its secret.

        The store's ``PUT`` sets every omitted property to its default and every omitted
        tag to null, so the key and the tags are required: a caller cannot drop either by
        forgetting it.
        """
        ...

    def delete_webhook(self, webhook_id: str) -> None:
        """Delete a registered webhook."""
        ...


@runtime_checkable
class TamsWriteClient(TamsClient, Protocol):
    """The by-reference copy surface: raw Flow reads, URL-less segment reads, and writes.

    Used only with a credential holding the store's read, write and delete scopes. The
    read-only consumers keep depending on :class:`TamsClient`.
    """

    def get_flow_document(self, flow_id: str) -> Mapping[str, Any] | None:
        """Return one Flow's raw JSON (codec and essence included), or ``None``."""
        ...

    def get_segment_refs(
        self,
        flow_id: str,
        timerange: TamsTimeRange,
        *,
        page: str | None = None,
        limit: int = 300,
    ) -> TamsSegmentRefPage:
        """Return one page of Segments without URLs (``accept_get_urls=``)."""
        ...

    def put_flow(self, document: Mapping[str, Any]) -> bool:
        """Create or replace one Flow; ``True`` when the store created it (201)."""
        ...

    def put_flow_tag(self, flow_id: str, name: str, value: str) -> None:
        """Set one Flow tag."""
        ...

    def put_source_tag(self, source_id: str, name: str, value: str) -> None:
        """Set one Source tag."""
        ...

    def post_segments(
        self, flow_id: str, segments: Sequence[TamsSegmentRef]
    ) -> tuple[TamsSegmentPostFailure, ...]:
        """Register Segments in one bulk call, never retried; return the ones refused."""
        ...

    def delete_flow(self, flow_id: str) -> str | None:
        """Delete one Flow: ``None`` when it is gone, else the store's delete request id."""
        ...

    def get_delete_request(self, request_id: str) -> TamsDeleteRequest | None:
        """Return one flow delete request, or ``None`` when the store has none."""
        ...

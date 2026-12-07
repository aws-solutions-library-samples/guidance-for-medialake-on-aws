"""Retrieval for a PROVIDER channel — the tenant's Bedrock managed Knowledge Base.

The third channel kind. A lexical channel compiles a ``bool`` and dispatches it to a
projection; a vector channel embeds the query and asks the vector plane; a provider
channel hands the query TEXT to a service that owns its own embedding, index and
ranking, and gets back time-bounded segments of S3 objects. What this module does
is turn those segments into exactly the rows the vector path produces, so everything
downstream — fusion, moment merging, diversity, the page — sees one shape.

THREE THINGS ARE LOAD-BEARING
-----------------------------
**The join key is in the S3 key.** The knowledge base indexes the Derived bucket,
whose layout is ``tenant/{tenant_id}/assets/{asset_id}/representations/...``. A hit
therefore names its asset without a lookup, and — because the tenant is the first
segment — a hit for another tenant's object is REFUSED here even if the knowledge
base were somehow misconfigured to see one. The data source's inclusion prefix is
the primary confinement; this is the check that would catch it failing.

**The document is the ASSET's**, as for vector clips: the renderable row lives in
``asset`` and the segment's interval rides along as moment evidence. See the
long note in ``vector_retrieval`` for why relabelling a clip as a segment breaks the
read path — it applies verbatim.

**The lane never raises.** The gateway returns an outcome, and this module turns it
into a ``ChannelOutcome`` whose failure is distinguishable from an empty corpus. A
tenant whose knowledge base is throttled still gets every other lane, and the
response says which lane did not run.

"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger
from domain.channel_execution import (
    ChannelFailureReason,
    ChannelOutcome,
    ChannelSkipReason,
    channel_ok,
    channel_skipped,
    channel_unavailable,
)
from domain.moment_merge import MOMENT_KEY
from domain.profile import DEFAULT_MAX_CLIPS_PER_ASSET, SearchChannel, SemanticGranularity
from domain.search_provider import SearchProvider
from infra.bedrock_kb_gateway import RetrievedSegment, RetrieveOutcome
from infra.vector_retrieval import collapse_to_assets, expand_to_moments

logger = Logger(child=True)

_START_MS = "start_ms"
_END_MS = "end_ms"

#: Two layouts, one spine. The knowledge base reads the worker's MIRROR of the
#: tenant's proxies (``kb-source/{tenant}/assets/{asset}/representations/…`` in the
#: supplemental bucket — see ``bedrock_kb_gateway.KB_SOURCE_PREFIX`` for why), which
#: keeps Derived's ``assets/{asset}/representations/{rep}`` spine so the asset id is
#: read from the key the same way. The Derived form is accepted too, so a hit from a
#: KB that was pointed at Derived directly still joins.
#: Both URI forms Bedrock emits. The docs show ``s3://bucket/key``; the live Retrieve
#: response (us-east-1, 2026-09-17) carried ``https://bucket.s3.amazonaws.com/key``
#: (virtual-hosted style, region-qualified or not). Matching on the KEY after the host
#: makes the join independent of which form arrives.
_DERIVED_URI = re.compile(
    r"^(?:s3://[^/]+|https://[^/]+)/(?:tenant|kb-source)/(?P<tenant>[^/]+)/assets/(?P<asset>[^/]+)/representations/"
)

#: ``_file_type`` → the vocabulary the vector lanes already report as ``representation``
#: and the intent router weights by. IMAGE and VIDEO are both visual signal; AUDIO is audio.
_REPRESENTATION_FOR_FILE_TYPE = {"VIDEO": "visual", "IMAGE": "visual", "AUDIO": "audio"}

#: What a channel's declared modalities ask the KB to filter on. A channel that names
#: none searches every modality — the same "empty means all" convention namespaces use.
_FILE_TYPES_FOR_MODALITY = {"video": ("VIDEO",), "image": ("IMAGE",), "audio": ("AUDIO",)}


def route_alias_for(provider: SearchProvider) -> str:
    """What the row reports as its ``routeAlias`` — explainability, not a vector route."""
    return f"provider:{provider.provider_id}"


def file_types_for(channel: SearchChannel) -> tuple[str, ...]:
    types: list[str] = []
    for modality in channel.modalities:
        types.extend(_FILE_TYPES_FOR_MODALITY.get(modality.lower(), ()))
    return tuple(dict.fromkeys(types))


def hits_from_segments(
    segments: tuple[RetrievedSegment, ...] | list[RetrievedSegment], *, tenant_id: str
) -> list[dict[str, Any]]:
    """KB segments → the hit dicts ``expand_to_moments`` / ``collapse_to_assets`` consume.

    A segment whose key is not under THIS tenant's prefix is dropped and logged at
    WARNING: it should be impossible given the data source's inclusion prefix, so seeing
    one is a configuration fault worth an alarm, not a row worth rendering.
    """
    hits: list[dict[str, Any]] = []
    foreign = 0
    for segment in segments:
        match = _DERIVED_URI.match(segment.s3_uri)
        if match is None:
            logger.warning(
                "Knowledge base hit is not a Derived representation; dropped",
                extra={"s3_uri": segment.s3_uri},
            )
            continue
        if match.group("tenant") != tenant_id:
            foreign += 1
            continue
        hits.append(
            {
                "assetId": match.group("asset"),
                "score": segment.score,
                "startSeconds": segment.start_seconds,
                "endSeconds": segment.end_seconds,
                "representation": _REPRESENTATION_FOR_FILE_TYPE.get(segment.file_type, ""),
                "key": segment.s3_uri,
            }
        )
    if foreign:
        logger.warning(
            "Knowledge base returned objects outside the caller's tenant prefix; refused",
            extra={"tenant_id": tenant_id, "count": foreign},
        )
    return hits


def retrieve_provider_channel(
    channel: SearchChannel,
    provider: SearchProvider | None,
    *,
    query_text: str,
    tenant_id: str,
    index: str,
    k: int,
    retrieve: Callable[..., RetrieveOutcome],
    fetch_documents: Callable[..., dict[str, dict[str, Any]]],
    granularity: SemanticGranularity = SemanticGranularity.SEGMENT,
    max_clips_per_asset: int = DEFAULT_MAX_CLIPS_PER_ASSET,
) -> ChannelOutcome:
    """Retrieve one provider channel, returning its outcome. Never raises.

    Args:
        channel: The provider channel. Its ``provider_id`` names the tenant's provider.
        provider: The provider row the query path resolved, or ``None`` when the tenant
            has none / it is not the one the channel names.
        retrieve: ``(knowledge_base_id, query_text, number_of_results, rerank,
            file_types, region) -> RetrieveOutcome``.
        fetch_documents: ``([(index, doc_id)]) -> {doc_id: source}``.
    """
    if provider is None:
        return channel_skipped(
            channel.channel_id,
            index,
            reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value,
            detail=(
                f"channel {channel.channel_id!r} names provider {channel.provider_id!r}, "
                "which this tenant does not have"
            ),
        )
    if not provider.is_queryable:
        # A structural state, not an outage: the operator can see it on the provider
        # page and the fix is to wait (or to fix the provider), not to retry the search.
        return channel_skipped(
            channel.channel_id,
            index,
            reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value,
            detail=(
                f"provider {provider.provider_id!r} is {provider.status.value}; the knowledge "
                "base is not queryable until its first sync completes"
            ),
        )
    if not query_text.strip():
        return channel_skipped(
            channel.channel_id,
            index,
            reason=ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value,
            detail="no query text; a knowledge base retrieves by text",
        )

    outcome = retrieve(
        knowledge_base_id=provider.resources.knowledge_base_id,
        query_text=query_text,
        number_of_results=min(max(k, 1), provider.retrieve_depth or k),
        rerank=provider.rerank,
        file_types=file_types_for(channel),
        region=provider.region,
    )
    if not outcome.ok:
        return channel_unavailable(
            channel.channel_id,
            index,
            reason=ChannelFailureReason.CHANNEL_ERRORED.value,
            detail=(
                f"knowledge base {provider.resources.knowledge_base_id!r} retrieve failed: "
                f"{outcome.error}"
            ),
        )

    alias = route_alias_for(provider)
    hits = hits_from_segments(outcome.segments, tenant_id=tenant_id)
    ranked = (
        collapse_to_assets(hits, route_alias=alias)
        if granularity is SemanticGranularity.ASSET
        else expand_to_moments(hits, route_alias=alias, max_clips_per_asset=max_clips_per_asset)
    )
    if not ranked:
        return channel_ok(channel.channel_id, index, documents=(), scores=(), total=0)

    refs = list(dict.fromkeys((index, f"{tenant_id}:{asset_id}") for asset_id, _ in ranked))
    try:
        sources = fetch_documents(refs)
    except Exception as exc:  # noqa: BLE001 - the reason travels in the outcome
        return channel_unavailable(
            channel.channel_id,
            index,
            reason=ChannelFailureReason.CHANNEL_ERRORED.value,
            detail=f"could not load documents for {len(refs)} knowledge base hit(s): {exc}",
        )

    documents: list[dict[str, Any]] = []
    scores: list[float | None] = []
    missing = 0
    for asset_id, evidence in ranked:
        source = sources.get(f"{tenant_id}:{asset_id}")
        if source is None:
            # The proxy outlived its asset, or the KB has not yet dropped a deleted one
            # (dataDeletionPolicy applies on the next sync). Not substituted.
            missing += 1
            continue
        document = dict(source)
        document["score"] = evidence.score
        document[MOMENT_KEY] = evidence.as_payload()
        if evidence.start_seconds is not None and evidence.end_seconds is not None:
            document[_START_MS] = int(evidence.start_seconds * 1000)
            document[_END_MS] = int(evidence.end_seconds * 1000)
        documents.append(document)
        scores.append(evidence.score)

    if missing:
        logger.warning(
            "Knowledge base hits had no document in the projection",
            extra={"channel_id": channel.channel_id, "missing": missing, "matched": len(documents)},
        )

    return channel_ok(
        channel.channel_id,
        index,
        documents=tuple(documents),
        scores=tuple(scores),
        total=len(documents),
    )


__all__ = [
    "file_types_for",
    "hits_from_segments",
    "retrieve_provider_channel",
    "route_alias_for",
]

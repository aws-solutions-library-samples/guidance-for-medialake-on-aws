"""The seam to Amazon Bedrock for the managed Knowledge Base provider.

Two halves with two risk postures, kept in one module because they share the
request shapes Bedrock expects and nothing else in the search domain should know
those shapes:

**Management** (:class:`KnowledgeBaseAdmin`) — create, describe, sync and delete
the per-tenant knowledge base and its data source. Called by the provisioning
worker. It RAISES: a failed CreateKnowledgeBase is a fact the worker must record
on the provider row, so it must not be swallowed here.

**Retrieval** (:func:`retrieve`) — query a knowledge base on the search path.
Called by the content-search route for a ``provider`` channel. It NEVER RAISES:
it returns a :class:`RetrieveOutcome` whose ``error`` names the failure, and the
route turns that into a ``ChannelOutcome`` that is distinguishable from an empty
lane — the same contract ``rerank_gateway`` and ``intent_router_gateway`` carry, for
the same reason. A tenant whose knowledge base is unreachable still gets the
lexical and vector lanes, and the response says which lane did not run.

Request shapes are copied from the Bedrock user guide ("Create a managed
knowledge base", API tab) and the Retrieve API reference, verified against the
docs on 2026-09-17:

* KB: ``type: MANAGED``, ``embeddingModelType: CUSTOM``, the Marengo model ARN,
  ``embeddingDataType: FLOAT32`` (the user guide sample says ``FLOAT``; the live API
  rejects it — the enum is ``FLOAT32 | BINARY``), per-modality ``modelConfiguration`` segmentation, and
  a REQUIRED ``supplementalDataStorageConfiguration`` naming a bucket that is not
  the data source.
* Data source: ``type: MANAGED_KNOWLEDGE_BASE_CONNECTOR`` with ``connectorParameters
  {type: S3, version: "1", connectionConfiguration, filterConfiguration}``.
* Retrieve: ``retrievalConfiguration.managedSearchConfiguration`` (NOT
  ``vectorSearchConfiguration`` — that is for custom KBs), ``rerankingModelType``
  ``NONE`` or ``CUSTOM``. Results carry ``metadata._file_type``,
  ``_media_start_time_ms``, ``_media_end_time_ms`` and ``location.s3Location.uri``.

"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from domain.search_provider import KbRerankMode, SearchProvider

logger = Logger(child=True)

#: Marengo Embed 3.0's Bedrock model id. Mirrored from ``constants._services.search``;
#: the CDK constant builds the IAM grant, this builds the request, and a test pins
#: the two together.
EMBEDDING_MODEL_ID = "twelvelabs.marengo-embed-3-0-v1:0"

#: The proxy filenames the worker mirrors for the knowledge base, per modality.
PROXY_FILENAMES = {"video": "proxy.mp4", "audio": "proxy.mp3", "image": "proxy.webp"}

#: Cohere Rerank 3.5 — the one Bedrock rerank model offered in us-east-1.
_COHERE_RERANK_MODEL_ID = "cohere.rerank-v3-5:0"

#: Retrieve is on the search path and shares the ~29 s API Gateway envelope with every
#: other lane. Bedrock answers a managed KB in well under a second; a call that has not
#: returned in this long is a lane that failed, and the fused answer must not wait on it.
_RETRIEVE_TIMEOUT_SECONDS = 8
_RETRIEVE_CONNECT_TIMEOUT_SECONDS = 2

#: Tag every KB with the deployment so the deprovision sweeper's IAM condition can
#: scope deletes to it — KB ARNs carry a service-generated id, not our prefix.
DEPLOYMENT_TAG_KEY = "medialake:deployment"
TENANT_TAG_KEY = "medialake:tenant"


def _region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"


# ---------------------------------------------------------------------------
# Management
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeBaseSpec:
    """Everything CreateKnowledgeBase / CreateDataSource need beyond the provider."""

    service_role_arn: str
    #: The DERIVED bucket proxies are mirrored FROM (kept for the KB name/description).
    source_bucket: str
    supplemental_bucket: str
    #: The dedicated bucket proxies are mirrored INTO and the data source reads.
    mirror_bucket: str
    account_id: str
    deployment: str  # "{prefix}-{env}", the sweeper's tag value
    kb_name: str


class KnowledgeBaseAdmin:
    """Create/describe/sync/delete a tenant's managed knowledge base. RAISES on failure."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client or boto3.client("bedrock-agent", region_name=_region())

    # -- create ------------------------------------------------------------

    def create_knowledge_base(self, provider: SearchProvider, spec: KnowledgeBaseSpec) -> dict:
        """CreateKnowledgeBase for a MANAGED KB with Marengo as a custom multimodal model.

        Returns ``{"knowledge_base_id", "knowledge_base_arn", "status"}``. The KB is
        ``CREATING`` on return; the caller polls :meth:`describe_knowledge_base`.
        """
        response = self._client.create_knowledge_base(
            name=spec.kb_name,
            description=(
                f"Media Lake semantic search over tenant {provider.tenant_id} proxies "
                f"(TwelveLabs Marengo Embed 3.0)"
            ),
            roleArn=spec.service_role_arn,
            knowledgeBaseConfiguration=_kb_configuration(provider, spec),
            tags={
                DEPLOYMENT_TAG_KEY: spec.deployment,
                TENANT_TAG_KEY: provider.tenant_id,
            },
        )
        kb = response["knowledgeBase"]
        return {
            "knowledge_base_id": kb["knowledgeBaseId"],
            "knowledge_base_arn": kb["knowledgeBaseArn"],
            "status": kb.get("status"),
        }

    def create_data_source(
        self, provider: SearchProvider, spec: KnowledgeBaseSpec, knowledge_base_id: str
    ) -> dict:
        """CreateDataSource: the tenant's prefix of the Derived bucket, proxies only.

        ``dataDeletionPolicy: DELETE`` so a proxy removed from S3 leaves the index on the
        next sync — the alternative, RETAIN, would keep answering with segments of a
        deleted asset.
        """
        response = self._client.create_data_source(
            knowledgeBaseId=knowledge_base_id,
            name=f"{spec.kb_name}-derived",
            description=f"Viewing proxies for tenant {provider.tenant_id}",
            dataSourceConfiguration=_data_source_configuration(provider, spec),
            # LOAD-BEARING. Without this the data source defaults to TEXT parsing: every
            # proxy is "indexed" as an empty text document, no Marengo async invoke ever
            # happens, nothing is written to supplemental storage, and Retrieve returns
            # nothing — while the ingestion job reports COMPLETE with N indexed. Observed
            # live on a dev account; with it, the same 7 proxies retrieved by moment.
            vectorIngestionConfiguration={
                "parsingConfiguration": {"parsingStrategy": "MULTI_MODAL_EMBEDDINGS"}
            },
            dataDeletionPolicy="DELETE",
        )
        ds = response["dataSource"]
        return {"data_source_id": ds["dataSourceId"], "status": ds.get("status")}

    # -- describe ----------------------------------------------------------

    def describe_knowledge_base(self, knowledge_base_id: str) -> dict:
        kb = self._client.get_knowledge_base(knowledgeBaseId=knowledge_base_id)["knowledgeBase"]
        return {
            "knowledge_base_id": kb["knowledgeBaseId"],
            "knowledge_base_arn": kb.get("knowledgeBaseArn"),
            "status": kb.get("status"),
            "failure_reasons": list(kb.get("failureReasons", []) or []),
        }

    def describe_data_source(self, knowledge_base_id: str, data_source_id: str) -> dict:
        """A data source is CREATING for a short while after CreateDataSource returns,
        and StartIngestionJob is refused (ConflictException) until it is AVAILABLE."""
        ds = self._client.get_data_source(
            knowledgeBaseId=knowledge_base_id, dataSourceId=data_source_id
        )["dataSource"]
        return {
            "data_source_id": ds["dataSourceId"],
            "status": ds.get("status"),
            "failure_reasons": list(ds.get("failureReasons", []) or []),
        }

    def describe_ingestion_job(
        self, knowledge_base_id: str, data_source_id: str, job_id: str
    ) -> dict:
        job = self._client.get_ingestion_job(
            knowledgeBaseId=knowledge_base_id, dataSourceId=data_source_id, ingestionJobId=job_id
        )["ingestionJob"]
        stats = job.get("statistics", {}) or {}
        indexed = int(stats.get("numberOfNewDocumentsIndexed", 0) or 0) + int(
            stats.get("numberOfModifiedDocumentsIndexed", 0) or 0
        )
        return {
            "job_id": job["ingestionJobId"],
            "status": job.get("status"),
            "started_at": _iso(job.get("startedAt")),
            "updated_at": _iso(job.get("updatedAt")),
            "documents_indexed": indexed,
            "documents_failed": int(stats.get("numberOfDocumentsFailed", 0) or 0),
            "failure_reasons": list(job.get("failureReasons", []) or []),
        }

    # -- sync --------------------------------------------------------------

    def start_ingestion_job(
        self, knowledge_base_id: str, data_source_id: str, *, description: str = ""
    ) -> dict:
        job = self._client.start_ingestion_job(
            knowledgeBaseId=knowledge_base_id,
            dataSourceId=data_source_id,
            description=description or "Media Lake proxy sync",
        )["ingestionJob"]
        return {
            "job_id": job["ingestionJobId"],
            "status": job.get("status"),
            "started_at": _iso(job.get("startedAt")),
        }

    # -- delete ------------------------------------------------------------

    def delete_data_source(self, knowledge_base_id: str, data_source_id: str) -> bool:
        """``False`` when already gone."""
        try:
            self._client.delete_data_source(
                knowledgeBaseId=knowledge_base_id, dataSourceId=data_source_id
            )
        except ClientError as exc:
            if _is_not_found(exc):
                return False
            raise
        return True

    def delete_knowledge_base(self, knowledge_base_id: str) -> bool:
        """``False`` when already gone. Deletion is asynchronous on Bedrock's side."""
        try:
            self._client.delete_knowledge_base(knowledgeBaseId=knowledge_base_id)
        except ClientError as exc:
            if _is_not_found(exc):
                return False
            raise
        return True


def _kb_configuration(provider: SearchProvider, spec: KnowledgeBaseSpec) -> dict:
    return {
        "type": "MANAGED",
        "managedKnowledgeBaseConfiguration": {
            "embeddingModelType": "CUSTOM",
            "embeddingModelArn": (
                f"arn:aws:bedrock:{provider.region}::foundation-model/{EMBEDDING_MODEL_ID}"
            ),
            "embeddingModelConfiguration": {
                "bedrockEmbeddingModelConfiguration": {
                    "embeddingDataType": "FLOAT32",
                    "modelConfiguration": {
                        "version": "1",
                        "audio": {"segmentation": _segmentation(provider.audio_segmentation)},
                        "video": {"segmentation": _segmentation(provider.video_segmentation)},
                    },
                }
            },
            "supplementalDataStorageConfiguration": {
                "storageLocations": [
                    {
                        "type": "S3",
                        "s3Location": {"uri": f"s3://{spec.supplemental_bucket}"},
                    }
                ]
            },
        },
    }


def _segmentation(settings) -> dict:
    if settings.method.value == "fixed":
        return {"method": "fixed", "fixed": {"durationSec": settings.duration_sec}}
    return {"method": "dynamic", "dynamic": {"minDurationSec": settings.duration_sec}}


#: Where the tenant's proxies are MIRRORED for the knowledge base to read.
#:
#: Not the Derived bucket directly, and that was learned live: the managed S3
#: connector honours ``inclusionPrefixes`` but — in us-east-1 on 2026-09-17 — neither
#: ``inclusionPatterns`` nor ``exclusionPatterns`` had any effect (regex, glob,
#: basename-anchored and exclusion-only forms all tested; include matched nothing,
#: exclude filtered nothing), and ``mediaExtractionConfiguration`` is refused for
#: Marengo. Every representation's files share one prefix in Derived, so a
#: prefix-only filter over ``tenant/{id}/`` ingested 3,268 thumbnail tiles before it
#: was stopped — each one a paid Marengo invocation. The only reliable filter is
#: therefore the KEY LAYOUT: the worker copies exactly the viewing proxies into a
#: prefix that contains nothing else, and the KB reads that.
KB_SOURCE_PREFIX = "kb-source/"


def kb_source_prefix(tenant_id: str) -> str:
    return f"{KB_SOURCE_PREFIX}{tenant_id}/"


def kb_source_key(tenant_id: str, asset_id: str, representation_id: str, filename: str) -> str:
    """Mirrored key: ``kb-source/{tenant}/assets/{asset}/representations/{rep}/{filename}``.

    Keeps the ``assets/{asset}/representations/{rep}`` spine so the retrieval join
    (``infra.provider_retrieval``) reads the asset id from the key exactly as it does
    for the Derived layout.
    """
    return f"{kb_source_prefix(tenant_id)}assets/{asset_id}/representations/{representation_id}/{filename}"


def _data_source_configuration(provider: SearchProvider, spec: KnowledgeBaseSpec) -> dict:
    return {
        "type": "MANAGED_KNOWLEDGE_BASE_CONNECTOR",
        "managedKnowledgeBaseConnectorConfiguration": {
            "connectorParameters": {
                "type": "S3",
                "version": "1",
                "connectionConfiguration": {
                    # The dedicated MIRROR bucket, under the tenant's proxy prefix — see
                    # KB_SOURCE_PREFIX. A separate bucket from the supplemental one:
                    # Bedrock refuses a data source in the same bucket as its supplemental
                    # storage ("Use separate S3 buckets to avoid re-ingesting processed
                    # media" — observed live).
                    "bucketName": spec.mirror_bucket,
                    "bucketOwnerAccountId": spec.account_id,
                },
                "filterConfiguration": {
                    # The tenant's mirror prefix is the isolation boundary AND the
                    # file-type filter: nothing but proxies is ever written under it.
                    "inclusionPrefixes": [kb_source_prefix(provider.tenant_id)],
                },
                "deletionProtectionConfiguration": {"enableDeletionProtection": False},
            },
        },
    }


# ---------------------------------------------------------------------------
# Retrieval (never raises)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievedSegment:
    """One Retrieve hit, reduced to what the search path joins on and renders."""

    s3_uri: str
    score: float
    file_type: str  # VIDEO | AUDIO | IMAGE | "" when absent
    start_ms: int | None
    end_ms: int | None
    document_id: str | None = None

    @property
    def start_seconds(self) -> float | None:
        return None if self.start_ms is None else self.start_ms / 1000.0

    @property
    def end_seconds(self) -> float | None:
        return None if self.end_ms is None else self.end_ms / 1000.0


@dataclass(frozen=True)
class RetrieveOutcome:
    ok: bool
    segments: tuple[RetrievedSegment, ...] = ()
    error: str | None = None
    detail: str = ""
    elapsed_ms: int = 0


_runtime_client: Any | None = None


def _runtime() -> Any:
    global _runtime_client
    if _runtime_client is None:
        _runtime_client = boto3.client(
            "bedrock-agent-runtime",
            region_name=_region(),
            config=Config(
                connect_timeout=_RETRIEVE_CONNECT_TIMEOUT_SECONDS,
                read_timeout=_RETRIEVE_TIMEOUT_SECONDS,
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
    return _runtime_client


def reset_for_tests() -> None:
    global _runtime_client
    _runtime_client = None


def retrieve(
    *,
    knowledge_base_id: str,
    query_text: str,
    number_of_results: int,
    rerank: KbRerankMode = KbRerankMode.NONE,
    file_types: tuple[str, ...] = (),
    region: str | None = None,
    client: Any | None = None,
) -> RetrieveOutcome:
    """Query a managed knowledge base. Never raises.

    ``file_types`` narrows to a modality (VIDEO/AUDIO/IMAGE) via the ``_file_type``
    metadata Bedrock stamps on every multimodal chunk — the one filter a profile's
    channel can express.
    """
    started = time.monotonic()
    query = query_text.strip()
    if not query:
        return RetrieveOutcome(ok=True, segments=())

    request: dict[str, Any] = {
        "knowledgeBaseId": knowledge_base_id,
        "retrievalQuery": {"text": query[:10_000]},
        "retrievalConfiguration": {
            "managedSearchConfiguration": _managed_search_configuration(
                number_of_results=number_of_results,
                rerank=rerank,
                file_types=file_types,
                region=region or _region(),
            )
        },
    }
    try:
        response = (client or _runtime()).retrieve(**request)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        logger.warning(
            "Knowledge base retrieve failed",
            extra={"knowledge_base_id": knowledge_base_id, "error_code": code},
        )
        return RetrieveOutcome(
            ok=False,
            error=code,
            detail=str(exc)[:300],
            elapsed_ms=_ms_since(started),
        )
    except (BotoCoreError, TimeoutError, OSError) as exc:  # network, timeout
        logger.warning(
            "Knowledge base retrieve unreachable",
            extra={"knowledge_base_id": knowledge_base_id, "error": type(exc).__name__},
        )
        return RetrieveOutcome(
            ok=False,
            error=type(exc).__name__,
            detail=str(exc)[:300],
            elapsed_ms=_ms_since(started),
        )

    segments = tuple(
        s
        for s in (_segment_from_result(r) for r in response.get("retrievalResults", []) or [])
        if s is not None
    )
    return RetrieveOutcome(ok=True, segments=segments, elapsed_ms=_ms_since(started))


def _managed_search_configuration(
    *, number_of_results: int, rerank: KbRerankMode, file_types: tuple[str, ...], region: str
) -> dict:
    config: dict[str, Any] = {
        "numberOfResults": max(1, min(int(number_of_results), 100)),
    }
    if file_types:
        config["filter"] = (
            {"equals": {"key": "_file_type", "value": file_types[0]}}
            if len(file_types) == 1
            else {"in": {"key": "_file_type", "value": list(file_types)}}
        )
    if rerank is KbRerankMode.COHERE_RERANK_3_5:
        config["rerankingModelType"] = "CUSTOM"
        config["rerankingConfiguration"] = {
            "type": "BEDROCK_RERANKING_MODEL",
            "bedrockRerankingConfiguration": {
                "numberOfRerankedResults": config["numberOfResults"],
                "modelConfiguration": {
                    "modelArn": (
                        f"arn:aws:bedrock:{region}::foundation-model/{_COHERE_RERANK_MODEL_ID}"
                    )
                },
            },
        }
    else:
        config["rerankingModelType"] = "NONE"
    return config


def _segment_from_result(result: dict) -> RetrievedSegment | None:
    """Reduce one ``retrievalResults[]`` entry. ``None`` when it names no S3 object —
    an image result may arrive as inline bytes with no location, and a hit the search
    path cannot join to an asset is not a result it can render."""
    location = result.get("location", {}) or {}
    s3_uri = (location.get("s3Location", {}) or {}).get("uri")
    if not s3_uri:
        content = result.get("content", {}) or {}
        for key in ("video", "audio"):
            s3_uri = (content.get(key, {}) or {}).get("s3Uri")
            if s3_uri:
                break
    if not s3_uri:
        return None
    metadata = result.get("metadata", {}) or {}
    return RetrievedSegment(
        s3_uri=s3_uri,
        score=float(result.get("score", 0.0) or 0.0),
        file_type=str(metadata.get("_file_type", "") or ""),
        start_ms=_int_or_none(metadata.get("_media_start_time_ms")),
        end_ms=_int_or_none(metadata.get("_media_end_time_ms")),
        document_id=metadata.get("x-amz-bedrock-kb-document-id") or metadata.get("documentId"),
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _is_not_found(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code", "") in (
        "ResourceNotFoundException",
        "NotFoundException",
    )


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _ms_since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


__all__ = [
    "DEPLOYMENT_TAG_KEY",
    "EMBEDDING_MODEL_ID",
    "KB_SOURCE_PREFIX",
    "PROXY_FILENAMES",
    "KnowledgeBaseAdmin",
    "KnowledgeBaseSpec",
    "RetrieveOutcome",
    "RetrievedSegment",
    "TENANT_TAG_KEY",
    "kb_source_key",
    "kb_source_prefix",
    "reset_for_tests",
    "retrieve",
]

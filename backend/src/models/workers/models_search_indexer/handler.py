"""Models Search Indexer — syncs DynamoDB Streams to the OpenSearch models-0001 index.

Processes DynamoDB Streams events from the models-catalog table and indexes/deletes
**alias** and **provider model** documents in the ``models-0001`` OpenSearch index.
Processes records with SK starting with ``ALIAS#`` or ``PROVIDER_MODEL#``; every
other record in the table (providers, logical models, policy, budget, price
history) is skipped.

Documents are written in snake_case to match the search client's query schema
(``infra/search-client.ts``) and the canonical mapping in ``search_mappings.py``:
``tenant_id``, ``entity_type``, ``id``, ``name``, ``status``, ``capabilities``, etc.

Document IDs are TENANT-SCOPED (``{tenant_id}#{SK}``), so two tenants with the
same alias id hold separate documents.

"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

INDEX_NAME = "models-0001"
ALIAS_PREFIX = "ALIAS#"
PROVIDER_MODEL_PREFIX = "PROVIDER_MODEL#"

# Modalities that count as audio input for capability derivation. Mirrors
# AUDIO_MODALITIES in domain/catalog-resolver.ts.
_AUDIO_MODALITIES = ("audio", "speech")


def _get_os_client() -> Any:
    """Lazy-load the OpenSearch client from the opensearch-client layer."""
    from opensearch_client import get_client

    return get_client()


def _deserialize_image(image: dict[str, Any]) -> dict[str, Any]:
    """Convert a DynamoDB JSON image to a plain Python dict."""
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _derive_capabilities(
    input_modalities: list[str],
    output_modalities: list[str],
    analyses_audio: bool = False,
    *,
    declared: frozenset[str] = frozenset(),
    inference_types: list[str] | None = None,
) -> list[str]:
    """Derive capabilities from modalities. Mirrors deriveCapabilities in
    ``domain/catalog-resolver.ts`` so the search facet and the picker agree.

    ``analyses_audio`` is true for a row declaring ``audioAnalysis``: a model that
    READS sound. It derives neither the generative ``audio`` capability (AudioShake's
    stem models return audio files, which would otherwise file them beside
    text-to-speech) nor ``chat`` — not from a transcript-in, text-out pair, and not
    from the fallback, which exists for under-described rows and this one declares
    its contract.

    ``declared`` are the capabilities a row declares by carrying their spec, as the TS does:
    ``media-embedding`` (``mediaEmbedding``), ``decide`` (``decision``) and ``vision``
    (``vision``). Their defining terms appear in no modality list, so without them a vision
    model (image in, labels out) fell through to the ``chat`` fallback.
    """
    inp = [m.lower() for m in input_modalities]
    out = [m.lower() for m in output_modalities]
    caps: list[str] = []
    if "image" in out:
        caps.append("image")
    if "video" in out:
        caps.append("video")
    if any(m in _AUDIO_MODALITIES for m in out) and not analyses_audio:
        caps.append("audio")
    if "embedding" in out or any("embed" in str(t).lower() for t in inference_types or []):
        caps.append("embed")
    if any(m in _AUDIO_MODALITIES for m in inp) and "text" in out:
        caps.append("transcribe")
    for cap in ("media-embedding", "decide", "vision", "segment", "upscale"):
        if cap in declared:
            caps.append(cap)
    if not analyses_audio and (not caps or ("text" in out and "text" in inp)):
        caps.append("chat")
    return caps


#: Row fields whose presence declares a capability (``deriveCapabilities`` in the TS).
_DECLARED = {
    "mediaEmbedding": "media-embedding",
    "decision": "decide",
    "vision": "vision",
    "segmentation": "segment",
    # A SeedVR2 row declares `upscale`; without it the Upscale pickers found no model.
    "upscale": "upscale",
}


def _number_or_none(value: Any) -> float | None:
    """A DynamoDB number (``Decimal``) as a float for a ``float`` mapping, else None.

    ``bool`` is excluded explicitly: it is an ``int`` subclass, and a stray
    ``True`` indexed as 1.0 credits per minute would be a price nobody set.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return float(value)


def _strings_or_none(value: Any) -> list[str] | None:
    """A list of strings as stored, or None when the row carries none."""
    if not isinstance(value, list):
        return None
    return [str(v) for v in value]


def _huggingface_fields(spec: Any) -> dict[str, Any]:
    """The Hugging Face row spec as flat index fields, or nulls when there is none."""
    keys = ("repo", "downstream", "mappedId", "task", "trust", "license")
    names = ("hf_repo", "hf_downstream", "hf_mapped_id", "hf_task", "hf_trust", "hf_license")
    s = spec if isinstance(spec, dict) else {}
    return {n: (str(s[k]) if s.get(k) else None) for n, k in zip(names, keys, strict=True)}


def _to_alias_document(item: dict[str, Any]) -> dict[str, Any]:
    """Map a deserialized DynamoDB alias item to a flat snake_case OpenSearch document.

    Alias business attributes are stored camelCase by the Models Service; the
    search index uses snake_case. A single ``capability`` is indexed as a
    one-element ``capabilities`` list so the capability filter works uniformly.
    """
    capability = item.get("capability", "")
    return {
        "tenant_id": item.get("tenantId", ""),
        "entity_type": "alias",
        "id": item.get("aliasId", ""),
        "name": item.get("displayName", ""),
        "description": item.get("description", ""),
        "status": item.get("status", ""),
        "capabilities": [capability] if capability else [],
        "tags": item.get("tags", []),
        "enabled": item.get("enabled", True),
        "route_count": len(item.get("routes", []) or []),
        "created_by": item.get("createdBy", ""),
        "created_at": item.get("createdAt", ""),
        "updated_at": item.get("updatedAt", ""),
        "version": item.get("version", 1),
    }


def _to_provider_model_document(item: dict[str, Any]) -> dict[str, Any]:
    """Map a deserialized DynamoDB provider-model item to a flat OpenSearch document.

    Modalities are lowercased at index time: Bedrock syncs ``TEXT``/``IMAGE``
    while fal syncs ``text``/``image`` — one facet vocabulary or the modality
    filters split per provider.
    """
    input_modalities = [str(m).lower() for m in item.get("inputModalities", []) or []]
    output_modalities = [str(m).lower() for m in item.get("outputModalities", []) or []]
    last_synced = item.get("lastSyncedAt", "")
    audio_analysis = item.get("audioAnalysis")
    analysis = audio_analysis if isinstance(audio_analysis, dict) else {}
    return {
        "tenant_id": item.get("tenantId", ""),
        "entity_type": "provider_model",
        "id": f"{item.get('providerId', '')}/{item.get('providerModelId', '')}",
        "name": item.get("modelName", "") or item.get("providerModelId", ""),
        # The provider's own description where it publishes one (AudioShake), else
        # empty as before. The same analysed prose field alias documents use, and
        # the provider-model text search does not query it, so ranking is unchanged.
        "description": item.get("description") or "",
        "status": item.get("status", ""),
        "capabilities": _derive_capabilities(
            input_modalities,
            output_modalities,
            analyses_audio=isinstance(audio_analysis, dict),
            declared=frozenset(c for f, c in _DECLARED.items() if item.get(f)),
            inference_types=list(item.get("inferenceTypesSupported", []) or []),
        ),
        "provider_id": item.get("providerId", ""),
        "provider_model_id": item.get("providerModelId", ""),
        "provider_name": item.get("providerName", ""),
        "region": item.get("region", ""),
        "input_modalities": input_modalities,
        "output_modalities": output_modalities,
        "inference_types": item.get("inferenceTypesSupported", []) or [],
        "streaming": bool(item.get("responseStreamingSupported", False)),
        # Projected so the grid shows the same data-handling label whether it read
        # the catalog table or the search index. Coerced to a real boolean rather
        # than passed through, because a document missing the field and a document
        # holding null must both read as "not known to train" on the query side —
        # the API layer is where absence is turned back into a policy decision.
        "trains_on_input": bool(item.get("trainsOnInput", False)),
        # Projected for the same reason: without it the grid, which reads this
        # index, showed non-invocable models (ElevenLabs voice changer / voice
        # design / realtime) as plain "Active". Always written — null when the
        # model is invocable — so a reindex clears a reason that went away.
        "unsupported_reason": item.get("unsupportedReason") or None,
        # Provider entitlement. Always written, `enabled` when the row carries none
        # (every provider without an entitlement concept), so the access filter is a
        # term query. `request_access` is what the grid shows as "Access required".
        "access": item.get("access") or "enabled",
        # Provider-published details (AudioShake today). Always written, null when
        # absent, for the same reason as `unsupported_reason`: a reindex clears a
        # value the provider stopped publishing. The last three are lifted out of
        # the row's `audioAnalysis` spec so the grid can read them flat.
        "category": item.get("category") or None,
        "credits_per_minute": _number_or_none(item.get("creditsPerMinute")),
        "max_duration_seconds": _number_or_none(analysis.get("maxDurationSeconds")),
        "output_formats": _strings_or_none(analysis.get("outputFormats")),
        "supported_languages": _strings_or_none(analysis.get("supportedLanguages")),
        # Hugging Face rows: the pinned repo/downstream and the trust level, flat so the
        # grid can show a trust badge from the index (runtime-models-huggingface 2.7).
        # Always written, null on other providers, so a reindex clears them.
        **_huggingface_fields(item.get("huggingface")),
        "last_synced_at": last_synced,
        # updated_at mirrors last_synced_at so the shared default sort
        # (updated_at desc) is meaningful for both document shapes.
        "updated_at": last_synced,
    }


def _sk_value(keys: dict[str, Any]) -> str:
    """Extract the SK string from DynamoDB Keys."""
    sk_raw = keys.get("SK", {})
    return sk_raw.get("S", "") if isinstance(sk_raw, dict) else str(sk_raw)


def _pk_tenant(keys: dict[str, Any]) -> str:
    """Extract the tenant id from the PK (``TENANT#{tenantId}``)."""
    pk_raw = keys.get("PK", {})
    pk_value = pk_raw.get("S", "") if isinstance(pk_raw, dict) else str(pk_raw)
    return pk_value.removeprefix("TENANT#")


def _doc_id(tenant_id: str, sk_value: str) -> str:
    """Tenant-scoped OpenSearch document id."""
    return f"{tenant_id}#{sk_value}"


@tracer.capture_method
def _process_record(record: dict[str, Any], os_client: Any) -> None:
    """Process a single DynamoDB Streams record."""
    event_name = record.get("eventName", "")
    dynamodb_data = record.get("dynamodb", {})
    keys = dynamodb_data.get("Keys", {})

    sk_value = _sk_value(keys)
    is_alias = sk_value.startswith(ALIAS_PREFIX)
    is_provider_model = sk_value.startswith(PROVIDER_MODEL_PREFIX)
    if not is_alias and not is_provider_model:
        logger.debug("Skipping non-indexed record", extra={"sk": sk_value})
        return

    tenant_id = _pk_tenant(keys)
    doc_id = _doc_id(tenant_id, sk_value)

    if event_name in ("INSERT", "MODIFY"):
        new_image = dynamodb_data.get("NewImage")
        if not new_image:
            logger.warning("No NewImage in INSERT/MODIFY record", extra={"doc_id": doc_id})
            return

        item = _deserialize_image(new_image)
        doc = _to_alias_document(item) if is_alias else _to_provider_model_document(item)
        os_client.index(index=INDEX_NAME, id=doc_id, body=doc)
        logger.info("Indexed document", extra={"doc_id": doc_id, "event": event_name})

    elif event_name == "REMOVE":
        os_client.delete(index=INDEX_NAME, id=doc_id, ignore=[404])
        logger.info("Deleted document from index", extra={"doc_id": doc_id})

    else:
        logger.debug("Ignoring unknown event", extra={"event_name": event_name})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """DynamoDB Streams event handler — sync alias + provider-model records to OpenSearch."""
    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return {"batchItemFailures": []}

    os_client = _get_os_client()
    failures: list[dict[str, str]] = []

    for record in records:
        try:
            _process_record(record, os_client)
        except Exception:
            event_id = record.get("eventID", "")
            keys = record.get("dynamodb", {}).get("Keys", {})
            logger.exception("Failed to process record", extra={"keys": keys, "eventID": event_id})
            failures.append({"itemIdentifier": event_id})

    if failures:
        logger.warning(
            "Some records failed",
            extra={"failed": len(failures), "total": len(records)},
        )

    return {"batchItemFailures": failures}

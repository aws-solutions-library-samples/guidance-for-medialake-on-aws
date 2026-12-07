"""Search-provider persistence in the search-owned table.

Key layout (same table as the profile read model, ``SearchServiceStack``):

    PK = TENANT#{tenant_id}   SK = SEARCHPROVIDER#{provider_id}
    PK = TENANT#{tenant_id}   SK = SEARCHPROVIDER#ACTIVE        (singleton pointer)

**The pointer is the one-per-tenant rule.** A tenant's knowledge base is an
account-level, billed resource whose data source already spans the tenant's whole
proxy prefix, so a second one is the same bill for the same answers. Rather than
"query then insert" — which two concurrent POSTs both pass — the create writes the
provider row and the pointer in ONE transaction, with ``attribute_not_exists`` on the
pointer. The second POST fails the condition and is answered 409, and the losing
request never publishes the event that would have minted a second KB.

The pointer is removed only when the provider row is, at the end of the deletion
path, so a tenant cannot add a replacement while the old KB is still being torn
down — which is the window in which two KBs would coexist and both be billed.

Every float is stored stringified and every enum by value, as the profile store does.

"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError
from domain.search_provider import (
    DEFAULT_RETRIEVE_DEPTH,
    KbRerankMode,
    ProviderResources,
    ProviderStatus,
    SearchProvider,
    SegmentationMethod,
    SegmentationSettings,
)

from shared_utilities.exceptions import ConflictError, NotFoundError

logger = Logger(child=True)

SEARCH_CONFIG_TABLE_ENV_VAR = "SEARCH_CONFIG_TABLE_NAME"

_SK_PREFIX = "SEARCHPROVIDER#"
_SK_ACTIVE_POINTER = "SEARCHPROVIDER#ACTIVE"

_dynamodb = None
_client = None


def _table():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb.Table(_table_name())


def _low_level_client():
    """A plain client for ``transact_write_items``.

    NOT ``_table().meta.client``: the resource's client carries a transform that
    re-wraps attribute values, so an item already in the low-level ``{"S": ...}``
    form is serialized twice and the transaction is cancelled with a bare
    ``TypeError`` for a reason — which the conflict handling below would then have
    mistaken for "the slot is taken".
    """
    global _client
    if _client is None:
        _client = boto3.client("dynamodb")
    return _client


def _table_name() -> str:
    return os.environ.get(SEARCH_CONFIG_TABLE_ENV_VAR, "")


def _pk(tenant_id: str) -> str:
    # Tenant partitioning is mandatory; never hand-concatenate elsewhere.
    return f"TENANT#{tenant_id}"


def _sk(provider_id: str) -> str:
    sk = f"{_SK_PREFIX}{provider_id}"
    if sk == _SK_ACTIVE_POINTER:
        raise ValueError("provider_id 'ACTIVE' collides with the singleton pointer")
    return sk


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def _segmentation_to_item(s: SegmentationSettings) -> dict[str, Any]:
    return {"method": s.method.value, "duration_sec": s.duration_sec}


def _segmentation_from_item(raw: Any) -> SegmentationSettings:
    if not isinstance(raw, dict):
        return SegmentationSettings()
    try:
        method = SegmentationMethod(raw.get("method", SegmentationMethod.DYNAMIC.value))
    except ValueError:
        method = SegmentationMethod.DYNAMIC
    return SegmentationSettings(method=method, duration_sec=int(raw.get("duration_sec", 4)))


def _resources_to_item(r: ProviderResources) -> dict[str, Any]:
    return {k: v for k, v in r.__dict__.items() if v is not None}


def _resources_from_item(raw: Any) -> ProviderResources:
    if not isinstance(raw, dict):
        return ProviderResources()
    known = set(ProviderResources.__dataclass_fields__)
    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in known:
            continue
        # DynamoDB hands numbers back as Decimal; the two counts are ints.
        if key in ("documents_indexed", "documents_failed") and value is not None:
            cleaned[key] = int(value)
        else:
            cleaned[key] = value
    return ProviderResources(**cleaned)


def provider_to_item(provider: SearchProvider) -> dict[str, Any]:
    return {
        "PK": _pk(provider.tenant_id),
        "SK": _sk(provider.provider_id),
        "entity_type": "SEARCH_PROVIDER",
        "tenant_id": provider.tenant_id,
        "provider_id": provider.provider_id,
        "kind": provider.kind,
        "name": provider.name,
        "description": provider.description,
        "region": provider.region,
        "status": provider.status.value,
        "audio_segmentation": _segmentation_to_item(provider.audio_segmentation),
        "video_segmentation": _segmentation_to_item(provider.video_segmentation),
        "include_images": provider.include_images,
        "rerank": provider.rerank.value,
        "retrieve_depth": provider.retrieve_depth,
        "resources": _resources_to_item(provider.resources),
        "last_error": provider.last_error,
        "created_by": provider.created_by,
        "created_at": provider.created_at,
        "updated_at": provider.updated_at,
        "revision": provider.revision,
    }


def item_to_provider(item: dict[str, Any]) -> SearchProvider:
    try:
        status = ProviderStatus(item.get("status", ProviderStatus.PROVISIONING.value))
    except ValueError:
        status = ProviderStatus.FAILED
    try:
        rerank = KbRerankMode(item.get("rerank", KbRerankMode.NONE.value))
    except ValueError:
        rerank = KbRerankMode.NONE
    return SearchProvider(
        tenant_id=item["tenant_id"],
        provider_id=item["provider_id"],
        kind=item["kind"],
        name=item.get("name", ""),
        description=item.get("description", "") or "",
        region=item["region"],
        status=status,
        audio_segmentation=_segmentation_from_item(item.get("audio_segmentation")),
        video_segmentation=_segmentation_from_item(item.get("video_segmentation")),
        include_images=bool(item.get("include_images", True)),
        rerank=rerank,
        retrieve_depth=int(item.get("retrieve_depth", DEFAULT_RETRIEVE_DEPTH)),
        resources=_resources_from_item(item.get("resources")),
        last_error=item.get("last_error"),
        created_by=item.get("created_by", "") or "",
        created_at=item.get("created_at", "") or "",
        updated_at=item.get("updated_at", "") or "",
        revision=int(item.get("revision", 1)),
    )


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_provider(tenant_id: str, provider_id: str) -> SearchProvider | None:
    resp = _table().get_item(Key={"PK": _pk(tenant_id), "SK": _sk(provider_id)})
    item = resp.get("Item")
    return item_to_provider(item) if item else None


def require_provider(tenant_id: str, provider_id: str) -> SearchProvider:
    provider = get_provider(tenant_id, provider_id)
    if provider is None:
        raise NotFoundError(f"Search provider {provider_id} not found")
    return provider


def get_active_provider_id(tenant_id: str) -> str | None:
    resp = _table().get_item(Key={"PK": _pk(tenant_id), "SK": _SK_ACTIVE_POINTER})
    item = resp.get("Item")
    return item.get("provider_id") if item else None


def get_active_provider(tenant_id: str) -> SearchProvider | None:
    """The tenant's one provider, or ``None``. What the query path reads."""
    provider_id = get_active_provider_id(tenant_id)
    if provider_id is None:
        return None
    return get_provider(tenant_id, provider_id)


def list_providers(tenant_id: str) -> list[SearchProvider]:
    """Every provider row for the tenant — at most one today, but a list so the API
    shape survives a second kind without a change."""
    resp = _table().query(
        KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
        ExpressionAttributeValues={":pk": _pk(tenant_id), ":sk": _SK_PREFIX},
    )
    providers = []
    for item in resp.get("Items", []):
        if item.get("SK") == _SK_ACTIVE_POINTER:
            continue
        providers.append(item_to_provider(item))
    return providers


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def create_provider(provider: SearchProvider) -> SearchProvider:
    """Write the provider AND claim the tenant's singleton slot, atomically.

    Raises :class:`ConflictError` when the tenant already has a provider — in any
    state, including ``deleting`` — so the API answers 409 and publishes nothing.
    """
    table_name = _table_name()
    item = provider_to_item(provider)
    serializer = TypeSerializer()
    try:
        _low_level_client().transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": {k: serializer.serialize(v) for k, v in item.items()},
                        "ConditionExpression": "attribute_not_exists(SK)",
                    }
                },
                {
                    "Put": {
                        "TableName": table_name,
                        "Item": {
                            "PK": {"S": _pk(provider.tenant_id)},
                            "SK": {"S": _SK_ACTIVE_POINTER},
                            "entity_type": {"S": "SEARCH_PROVIDER_ACTIVE"},
                            "tenant_id": {"S": provider.tenant_id},
                            "provider_id": {"S": provider.provider_id},
                            "updated_at": {"S": _now()},
                        },
                        "ConditionExpression": "attribute_not_exists(SK)",
                    }
                },
            ]
        )
    except ClientError as exc:
        if _cancelled_by_condition(exc):
            raise ConflictError(
                "This tenant already has a search provider; a Bedrock knowledge base is "
                "one per tenant. Delete the existing provider before adding another."
            ) from exc
        raise
    return provider


def _cancelled_by_condition(exc: ClientError) -> bool:
    """True only when the transaction lost to a CONDITION, not to any other cause.

    ``TransactionCanceledException`` is raised for every cancellation reason —
    throttling, a validation error, a serialization fault — and reporting all of
    them as "already exists" would hide a real bug behind a plausible 409.
    """
    error = exc.response.get("Error", {})
    if error.get("Code") == "ConditionalCheckFailedException":
        return True
    if error.get("Code") != "TransactionCanceledException":
        return False
    reasons = exc.response.get("CancellationReasons", []) or []
    return any(r.get("Code") == "ConditionalCheckFailed" for r in reasons)


def update_provider(provider: SearchProvider, *, expected_revision: int) -> SearchProvider:
    """Replace a provider row, optimistic on ``revision``.

    The worker and the API both write status; the condition makes a stale write
    (a worker finishing a job the operator already deleted, say) fail loudly rather
    than resurrect a row.
    """
    try:
        _table().put_item(
            Item=provider_to_item(provider),
            ConditionExpression="revision = :expected",
            ExpressionAttributeValues={":expected": expected_revision},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ConflictError(
                f"Search provider {provider.provider_id} was modified concurrently "
                f"(expected revision {expected_revision})"
            ) from exc
        raise
    return provider


def delete_provider(tenant_id: str, provider_id: str) -> None:
    """Remove the row AND release the singleton slot, atomically.

    The pointer is deleted only if it still names THIS provider, so a stale
    deletion cannot release a slot a newer provider has since claimed.
    """
    table_name = _table_name()
    try:
        _low_level_client().transact_write_items(
            TransactItems=[
                {
                    "Delete": {
                        "TableName": table_name,
                        "Key": {"PK": {"S": _pk(tenant_id)}, "SK": {"S": _sk(provider_id)}},
                    }
                },
                {
                    "Delete": {
                        "TableName": table_name,
                        "Key": {"PK": {"S": _pk(tenant_id)}, "SK": {"S": _SK_ACTIVE_POINTER}},
                        "ConditionExpression": ("attribute_not_exists(SK) OR provider_id = :pid"),
                        "ExpressionAttributeValues": {":pid": {"S": provider_id}},
                    }
                },
            ]
        )
    except ClientError as exc:
        if _cancelled_by_condition(exc):
            # The pointer names another provider: release nothing, but the row is
            # still ours to remove.
            _table().delete_item(Key={"PK": _pk(tenant_id), "SK": _sk(provider_id)})
            return
        raise


def claim_stale_nudge(tenant_id: str, provider_id: str, *, not_before: str) -> bool:
    """Claim the right to nudge a stale provider row — at most once per stale window.

    A conditional stamp on a separate attribute, NOT a revision bump: the worker's own
    writes are optimistic on ``revision``, and a reader must never make them conflict.
    Succeeds when no reader has nudged since ``not_before`` (an ISO timestamp); every
    other concurrent or later reader in the window gets ``False`` and publishes nothing.
    Without it, every GET and every list of a stuck row published another sync request.
    """
    try:
        _table().update_item(
            Key={"PK": _pk(tenant_id), "SK": _sk(provider_id)},
            UpdateExpression="SET stale_nudged_at = :now",
            ConditionExpression=(
                "attribute_exists(SK) AND "
                "(attribute_not_exists(stale_nudged_at) OR stale_nudged_at < :since)"
            ),
            ExpressionAttributeValues={":now": _now(), ":since": not_before},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True

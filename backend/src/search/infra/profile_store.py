"""DynamoDB store for Search Profiles and their activated binding projections.

**This table is OWNED BY THE SEARCH DOMAIN** — ``search-config``, created in
``SearchServiceStack``. Nothing here touches another domain's table.

Profiles are AUTHORED in Config and PROJECTED here by
``workers/project_search_profiles`` from Config's lifecycle events. This module is
therefore a read model plus its projection writer: the query path reads it, the
worker writes it, and neither ever calls Config. That keeps another service off
the search request path entirely.

Three record families, all in the search-owned table:

    PK = TENANT#{tenant_id}   SK = SEARCHPROFILE#{profile_id}
    PK = TENANT#{tenant_id}   SK = SEARCHPROFILE#DEFAULT        (pointer row)
    PK = TENANT#{tenant_id}   SK = BINDINGPROJECTION#{projection}#{revision:06d}

**Why the bindings are projected here rather than read from Index Management**.
Index Management owns the physical mapping and mints projection
revisions; Search owns the *executable* binding projection it queries against.
The bridge is the ``ProjectionRevisionActivated`` EventBridge event, consumed by
a worker in this domain, which writes the row below. The query path then reads a
local row — never a synchronous cross-domain call, which the architecture forbids and which
would also put another service's latency on every search.

That mirrors the shipped ``SEARCHCONFIG#`` design this replaces: the projector
worker lives in the search domain and the read path is a single GetItem.

"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    DEFAULT_FUSION_DEPTH,
    DEFAULT_MAX_CLIPS_PER_ASSET,
    DEFAULT_MAX_MOMENT_SPAN_SECONDS,
    DEFAULT_MAX_ROWS_PER_ASSET,
    DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
    DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
    DEFAULT_RERANK_DEPTH,
    DEFAULT_RERANK_TIMEOUT_MS,
    DEFAULT_RRF_K,
    ChannelKind,
    Combination,
    Degradation,
    DegradationKind,
    EntitySettings,
    FacetBinding,
    FusionSettings,
    FusionStrategy,
    InlineCommand,
    KeywordFieldBinding,
    Normalization,
    ProfileStatus,
    RankingRule,
    RerankSettings,
    RetrievalMode,
    RoutingMode,
    ScopeFilter,
    ScopePolicy,
    SearchChannel,
    SearchProfile,
    SemanticGranularity,
    SortBinding,
    SyntaxPolicy,
)

from shared_utilities.exceptions import ConflictError, NotFoundError

logger = Logger(child=True)

#: The SEARCH-owned table (SearchServiceStack), not the config domain's table.
#: A cross-domain table read would violate the domain boundary; profiles are
#: search's own data, so they live in search's own store.
SEARCH_CONFIG_TABLE_ENV_VAR = "SEARCH_CONFIG_TABLE_NAME"

_SK_PROFILE_PREFIX = "SEARCHPROFILE#"
_SK_DEFAULT_POINTER = "SEARCHPROFILE#DEFAULT"
_SK_BINDINGS_PREFIX = "BINDINGPROJECTION#"

_dynamodb = None


def _table():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb.Table(os.environ.get(SEARCH_CONFIG_TABLE_ENV_VAR, ""))


def _pk(tenant_id: str) -> str:
    # Tenant partitioning is mandatory; never hand-concatenate elsewhere.
    return f"TENANT#{tenant_id}"


def _float_or_default(raw: Any, default: float) -> float:
    """A stored float, treating ONLY absence as "use the default".

    ``float(raw or default)`` is wrong for any setting whose zero is meaningful, and
    ``moment_adjacency_score_epsilon`` is exactly that: 0 disables adjacency merging, and
    ``0 or default`` silently turns it back on. An operator who switched a feature off
    would find it running, with the profile page showing 0.

    An unparseable value also falls back rather than raising: this is a read on the query
    path, and one malformed attribute must not take search down for a tenant.
    """
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning(
            "Unparseable float on a stored profile; using the default",
            extra={"raw": str(raw), "default": default},
        )
        return default


def _retrieval_mode_or_default(raw: Any) -> RetrievalMode:
    """A stored retrieval mode, defaulting to fusing every channel.

    Defaults rather than raising, and logs when it does: the two modes return visibly
    different result sets, so a profile that silently reverted to fusing every channel
    needs somewhere for "why is the keyword lane back" to point.
    """
    if raw is None or raw == "":
        return RetrievalMode.CHANNELS
    try:
        return RetrievalMode(str(raw))
    except ValueError:
        logger.warning(
            "Unknown retrieval_mode on a stored profile; ranking from every channel",
            extra={"raw": str(raw)},
        )
        return RetrievalMode.CHANNELS


def _granularity_or_default(raw: Any) -> SemanticGranularity:
    """A stored granularity, defaulting to per-segment.

    An unrecognized value defaults rather than raising, for the same reason as above — but
    it is logged, because the two values produce visibly different result sets and
    "results changed shape" needs somewhere to point.
    """
    if raw is None or raw == "":
        return SemanticGranularity.SEGMENT
    try:
        return SemanticGranularity(str(raw))
    except ValueError:
        logger.warning(
            "Unknown semantic_granularity on a stored profile; using per-segment",
            extra={"raw": str(raw)},
        )
        return SemanticGranularity.SEGMENT


def _sk(profile_id: str) -> str:
    """Sort key for a profile row.

    Guards the one id that collides with the tenant-default POINTER row. A profile
    created as ``DEFAULT`` would write ``SEARCHPROFILE#DEFAULT``, overwriting the
    pointer — and `list_profiles` filters that SK out as the pointer, so the profile
    would also be invisible in the listing. The tenant default would be silently lost
    with no error anywhere. Raising here means the collision cannot be written at all,
    rather than each call site having to remember it.
    """
    sk = f"{_SK_PROFILE_PREFIX}{profile_id}"
    if sk == _SK_DEFAULT_POINTER:
        raise ValueError(f"profile_id {profile_id!r} collides with the tenant-default pointer row")
    return sk


def _bindings_sk(projection: str, revision: int) -> str:
    return f"{_SK_BINDINGS_PREFIX}{projection}#{revision:06d}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def profile_to_item(profile: SearchProfile) -> dict[str, Any]:
    """Flatten a profile to a DynamoDB item (snake_case storage)."""
    return {
        "PK": _pk(profile.tenant_id),
        "SK": _sk(profile.profile_id),
        "GSI1PK": f"TENANT#{profile.tenant_id}#SEARCHPROFILE",
        "GSI1SK": f"STATUS#{profile.status.value}#{profile.profile_id}",
        "entity_type": "SEARCH_PROFILE",
        "tenant_id": profile.tenant_id,
        "profile_id": profile.profile_id,
        "revision": profile.revision,
        "status": profile.status.value,
        "name": profile.name,
        "description": profile.description,
        "icon": profile.icon,
        "allow_user_selection": profile.allow_user_selection,
        "selection_permission": profile.selection_permission,
        "allow_user_default": profile.allow_user_default,
        "targets": list(profile.targets),
        # Stored as a MAP, not a list of pairs: one weight per kind is the invariant,
        # and a map cannot express the same kind twice. Values are stringified for the
        # same reason boosts are — DynamoDB rejects Python floats.
        "merge_moments": profile.merge_moments,
        # Stringified like every other float here: DynamoDB rejects Python floats.
        "max_moment_span_seconds": str(profile.max_moment_span_seconds),
        "moment_adjacency_score_epsilon": str(profile.moment_adjacency_score_epsilon),
        "moment_adjacency_gap_seconds": str(profile.moment_adjacency_gap_seconds),
        # A StrEnum, so `str()` yields the wire value rather than `SemanticGranularity.X`.
        "semantic_granularity": str(profile.semantic_granularity),
        # A StrEnum too, so `str()` yields the wire value.
        "retrieval_mode": str(profile.retrieval_mode),
        "semantic_default": profile.semantic_default,
        "entities": profile.entities.as_dict(),
        "scope": profile.scope.as_dict(),
        "max_clips_per_asset": profile.max_clips_per_asset,
        # No `search_mode` column: it is DERIVED from the channels, so
        # storing it would create a second place for the same fact to be decided — and a
        # stored value that disagreed with the channels would be invisible.
        "show_semantic_toggle": profile.show_semantic_toggle,
        "syntax": profile.syntax.as_dict(),
        # Channels carry their own keyword fields, because a field is bound in exactly
        # one projection. A flat profile-level list could not say which index a field
        # belonged to.
        "channels": [
            {
                "channel_id": c.channel_id,
                "projection": c.projection,
                "kind": c.kind.value,
                "keyword_fields": [
                    {
                        "field_id": b.field_id,
                        "boost": str(b.boost),
                        "highlight": b.highlight,
                        "required": b.required,
                    }
                    for b in c.keyword_fields
                ],
                "namespaces": list(c.namespaces),
                "retrieve_depth": c.retrieve_depth,
                "route_alias": c.route_alias,
                "index_id": c.index_id,
                "embedding_set_id": c.embedding_set_id,
                "model_id": c.model_id,
                "model_version": c.model_version,
                "model_provider_id": c.model_provider_id,
                "dimensions": c.dimensions,
                "modalities": list(c.modalities),
                "representation_ids": list(c.representation_ids),
                "provider_id": c.provider_id,
                # The channel's grammar override (2); absent means the profile's.
                **({"syntax": c.syntax.as_dict()} if c.syntax is not None else {}),
            }
            for c in profile.channels
        ],
        "scope_filters": [
            {
                "filter_id": f.filter_id,
                "field_id": f.field_id,
                "operator": f.operator,
                "value": f.value,
            }
            for f in profile.scope_filters
        ],
        "fusion": {
            "strategy": profile.fusion.strategy.value,
            "rrf_k": profile.fusion.rrf_k,
            "normalization": profile.fusion.normalization.value,
            "combination": profile.fusion.combination.value,
            # Stringified for the same reason `ranking_rules` boosts are: DynamoDB
            # rejects Python floats outright, and a fusion weight is the one input here
            # that is naturally fractional.
            "channel_weights": {
                str(k): str(v) for k, v in (profile.fusion.channel_weights or {}).items()
            },
            "depth": profile.fusion.depth,
            "routing_mode": profile.fusion.routing_mode.value,
        },
        "rerank": {
            "enabled": profile.rerank.enabled,
            # Written even when None so the attribute always exists: a row where the key is
            # absent and one where the model was deliberately cleared read the same on the
            # way back, and only one of them is a profile someone edited.
            "model_ref": profile.rerank.model_ref,
            "depth": profile.rerank.depth,
            "timeout_ms": profile.rerank.timeout_ms,
        },
        "max_rows_per_asset": profile.max_rows_per_asset,
        "facets": [
            {
                "field_id": b.field_id,
                "control": b.control,
                "required": b.required,
                **({"label": b.label} if b.label else {}),
            }
            for b in profile.facets
        ],
        "sorts": [
            {
                "field_id": b.field_id,
                "default_order": b.default_order,
                "required": b.required,
            }
            for b in profile.sorts
        ],
        "inline_commands": [c.as_dict() for c in profile.inline_commands],
        # DynamoDB rejects Python floats outright, so every numeric that reaches
        # storage is stringified here and parsed back on read. Keeping the cast at
        # this boundary means the domain and the API keep real numbers — a
        # Decimal leaking into the query builder would break boost arithmetic.
        "ranking_rules": [
            {
                "ruleId": r.rule_id,
                "kind": r.kind,
                "when": {
                    "fieldId": r.field_id,
                    "operator": r.operator,
                    "value": str(r.value) if isinstance(r.value, float) else r.value,
                },
                "boost": str(r.boost),
            }
            for r in profile.ranking_rules
        ],
        "suggest_field_ids": list(profile.suggest_field_ids),
        "degradations": [d.as_dict() for d in profile.degradations],
        "is_tenant_default": profile.is_tenant_default,
        "updated_at": _now(),
    }


def item_to_profile(item: dict[str, Any]) -> SearchProfile:
    """Rebuild a profile from its stored item, tolerating older shapes."""
    syntax = SyntaxPolicy.from_dict(item.get("syntax"))
    return SearchProfile(
        profile_id=item["profile_id"],
        tenant_id=item["tenant_id"],
        name=item.get("name", ""),
        revision=int(item.get("revision", 1)),
        status=ProfileStatus(item.get("status", "draft")),
        description=item.get("description", "") or "",
        icon=item.get("icon"),
        allow_user_selection=bool(item.get("allow_user_selection", True)),
        selection_permission=item.get("selection_permission"),
        allow_user_default=bool(item.get("allow_user_default", True)),
        targets=tuple(item.get("targets") or ("assets",)),
        # Sorted on read because a DynamoDB map has no order, and an unordered tuple
        # would make the emitted query body differ run to run for one stored profile.
        merge_moments=bool(item.get("merge_moments", True)),
        max_moment_span_seconds=float(
            item.get("max_moment_span_seconds") or DEFAULT_MAX_MOMENT_SPAN_SECONDS
        ),
        # `or DEFAULT` is wrong for the epsilon: 0 is a MEANINGFUL value that disables
        # adjacency merging, and `0 or DEFAULT` silently re-enables it. An absent
        # attribute is the only case that may fall back.
        moment_adjacency_score_epsilon=_float_or_default(
            item.get("moment_adjacency_score_epsilon"),
            DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
        ),
        moment_adjacency_gap_seconds=_float_or_default(
            item.get("moment_adjacency_gap_seconds"),
            DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
        ),
        semantic_granularity=_granularity_or_default(item.get("semantic_granularity")),
        retrieval_mode=_retrieval_mode_or_default(item.get("retrieval_mode")),
        semantic_default=bool(item.get("semantic_default", False)),
        entities=EntitySettings.from_dict(item.get("entities")),
        scope=ScopePolicy.from_dict(item.get("scope")),
        # `or DEFAULT` is safe here: the gate refuses 0, so 0 cannot be stored.
        max_clips_per_asset=int(item.get("max_clips_per_asset") or DEFAULT_MAX_CLIPS_PER_ASSET),
        show_semantic_toggle=bool(item.get("show_semantic_toggle", False)),
        syntax=syntax,
        channels=tuple(
            SearchChannel(
                channel_id=str(c.get("channel_id") or ""),
                projection=str(c.get("projection") or ""),
                # An unknown kind degrades the channel to lexical rather than failing the
                # whole projection: a row written by a newer revision must not make an
                # entire profile unreadable, and lexical is the half that can actually run.
                kind=(
                    ChannelKind(c["kind"])
                    if c.get("kind") in {k.value for k in ChannelKind}
                    else ChannelKind.LEXICAL
                ),
                keyword_fields=tuple(
                    KeywordFieldBinding(
                        field_id=b["field_id"],
                        boost=float(b.get("boost", 1.0)),
                        highlight=bool(b.get("highlight", False)),
                        required=bool(b.get("required", False)),
                    )
                    for b in c.get("keyword_fields") or []
                ),
                namespaces=tuple(c.get("namespaces") or ()),
                retrieve_depth=int(c.get("retrieve_depth") or 100),
                route_alias=c.get("route_alias"),
                index_id=c.get("index_id"),
                embedding_set_id=c.get("embedding_set_id"),
                model_id=c.get("model_id"),
                model_version=c.get("model_version"),
                model_provider_id=c.get("model_provider_id"),
                dimensions=int(c["dimensions"]) if c.get("dimensions") is not None else None,
                modalities=tuple(c.get("modalities") or ()),
                representation_ids=tuple(c.get("representation_ids") or ()),
                provider_id=c.get("provider_id"),
                syntax=SyntaxPolicy.from_dict(c["syntax"]) if c.get("syntax") else None,
            )
            for c in item.get("channels") or []
        ),
        scope_filters=tuple(
            ScopeFilter(
                filter_id=str(f.get("filter_id") or ""),
                field_id=str(f.get("field_id") or ""),
                operator=str(f.get("operator") or ""),
                value=f.get("value"),
            )
            for f in item.get("scope_filters") or []
        ),
        fusion=_fusion_from_item(item.get("fusion")),
        rerank=_rerank_from_item(item.get("rerank")),
        # `or DEFAULT` and not `int(item.get(..., DEFAULT))`: a row written before the
        # cap existed has no attribute, and a stored 0 cannot be published, so both
        # read as "unset" rather than as a cap that suppresses every row.
        max_rows_per_asset=int(item.get("max_rows_per_asset") or DEFAULT_MAX_ROWS_PER_ASSET),
        facets=tuple(
            FacetBinding(
                field_id=b["field_id"],
                control=b.get("control", "multiselect"),
                required=bool(b.get("required", False)),
                label=b.get("label") or None,
            )
            for b in item.get("facets") or []
        ),
        sorts=tuple(
            SortBinding(
                field_id=b["field_id"],
                default_order=b.get("default_order", "desc"),
                required=bool(b.get("required", False)),
            )
            for b in item.get("sorts") or []
        ),
        inline_commands=tuple(
            InlineCommand(
                command_id=c["commandId"],
                label=c.get("label", ""),
                field_ids=tuple(c.get("fieldIds") or ()),
                kind=c.get("kind", "searchFilter"),
                description=c.get("description", "") or "",
                aliases=tuple(c.get("aliases") or ()),
                icon=c.get("icon"),
                priority=int(c.get("priority", 100)),
            )
            for c in item.get("inline_commands") or []
        ),
        ranking_rules=tuple(
            RankingRule(
                rule_id=r["ruleId"],
                field_id=(r.get("when") or {}).get("fieldId", ""),
                operator=(r.get("when") or {}).get("operator", "equals"),
                value=(r.get("when") or {}).get("value"),
                boost=float(r.get("boost", 1.0)),
                kind=r.get("kind", "documentBoost"),
            )
            for r in item.get("ranking_rules") or []
        ),
        suggest_field_ids=tuple(item.get("suggest_field_ids") or ()),
        degradations=tuple(
            Degradation(
                kind=DegradationKind(d["kind"]),
                reason=d.get("reason", ""),
                field_id=d.get("fieldId"),
                feature=d.get("feature"),
                detail=d.get("detail", "") or "",
                user_visible=bool(d.get("userVisible", False)),
            )
            for d in item.get("degradations") or []
        ),
        is_tenant_default=bool(item.get("is_tenant_default", False)),
    )


# ---------------------------------------------------------------------------
# Profile CRUD
# ---------------------------------------------------------------------------


def put_profile(profile: SearchProfile, *, expected_revision: int | None = None) -> SearchProfile:
    """Create or replace a profile.

    ``expected_revision`` enables optimistic concurrency: an edit built from a
    stale read is rejected rather than silently clobbering a concurrent publish.
    """
    item = profile_to_item(profile)
    kwargs: dict[str, Any] = {"Item": item}
    if expected_revision is None:
        kwargs["ConditionExpression"] = "attribute_not_exists(SK)"
    else:
        kwargs["ConditionExpression"] = "revision = :expected"
        kwargs["ExpressionAttributeValues"] = {":expected": expected_revision}
    try:
        _table().put_item(**kwargs)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ConflictError(
                f"Profile {profile.profile_id} was modified concurrently "
                f"(expected revision {expected_revision})"
            ) from exc
        raise
    return profile


def put_profile_projection(profile: SearchProfile) -> bool:
    """Mirror a Config-authored profile into Search's local read model.

    Returns ``False`` when a NEWER revision is already stored, ``True`` when the mirror
    was written.

    The revision rule lives in the condition expression rather than in a preceding read
    by the caller. A read-then-write pair is not a guard: EventBridge delivery is
    at-least-once and unordered, and ``process_partial_response`` can run records
    concurrently across invocations, so two deliveries for the same profile could both
    read the older row, both pass the check, and let the LOWER revision land last. The
    mirror then served a stale profile until the next publish, with nothing in the logs
    showing a regression — the losing write logged success.

    ``revision <= :incoming`` rather than ``<``, so an at-least-once redelivery of the
    SAME revision still converges instead of being reported as stale.

    :func:`put_profile` uses an optimistic ``revision = :expected`` because there an
    AUTHOR may be racing another author and the edit must be rejected. Here the fact is
    already decided, so the older write is simply dropped.
    """
    try:
        _table().put_item(
            Item=profile_to_item(profile),
            ConditionExpression="attribute_not_exists(SK) OR #rev <= :incoming",
            ExpressionAttributeNames={"#rev": "revision"},
            ExpressionAttributeValues={":incoming": profile.revision},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    return True


def get_profile(tenant_id: str, profile_id: str) -> SearchProfile | None:
    resp = _table().get_item(Key={"PK": _pk(tenant_id), "SK": _sk(profile_id)})
    item = resp.get("Item")
    return item_to_profile(item) if item else None


def require_profile(tenant_id: str, profile_id: str) -> SearchProfile:
    profile = get_profile(tenant_id, profile_id)
    if profile is None:
        raise NotFoundError(f"Search profile {profile_id} not found")
    return profile


def list_profiles(tenant_id: str, *, status: str | None = None) -> list[SearchProfile]:
    """Every profile for a tenant, optionally filtered by status.

    Paginated: a single ``query`` returns at most 1 MB, and a truncated profile list
    is the kind of failure that reads as configuration — a profile "missing" from the
    settings surface, or a default that cannot be resolved — rather than as a paging
    bug. Cheap to do correctly, so it is done correctly regardless of how few
    profiles a tenant has today.
    """
    profiles: list[SearchProfile] = []
    kwargs: dict = {
        "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
        "ExpressionAttributeValues": {
            ":pk": _pk(tenant_id),
            ":sk": _SK_PROFILE_PREFIX,
        },
    }
    while True:
        resp = _table().query(**kwargs)
        for item in resp.get("Items", []):
            # Skip the default-pointer row, which shares the prefix.
            if item.get("SK") == _SK_DEFAULT_POINTER:
                continue
            if status and item.get("status") != status:
                continue
            profiles.append(item_to_profile(item))
        cursor = resp.get("LastEvaluatedKey")
        if not cursor:
            break
        kwargs["ExclusiveStartKey"] = cursor
    return sorted(profiles, key=lambda p: p.profile_id)


def delete_profile(tenant_id: str, profile_id: str) -> None:
    _table().delete_item(Key={"PK": _pk(tenant_id), "SK": _sk(profile_id)})


# ---------------------------------------------------------------------------
# Tenant default pointer
# ---------------------------------------------------------------------------


def set_default_profile(tenant_id: str, profile_id: str) -> None:
    """Point the tenant default at a profile.

    A pointer row rather than a flag on each profile: a flag would need a
    read-modify-write across every profile to stay single-valued, and a partial
    failure would leave two defaults.
    """
    _table().put_item(
        Item={
            "PK": _pk(tenant_id),
            "SK": _SK_DEFAULT_POINTER,
            "entity_type": "SEARCH_PROFILE_DEFAULT",
            "tenant_id": tenant_id,
            "profile_id": profile_id,
            "updated_at": _now(),
        }
    )


def get_default_profile_id(tenant_id: str) -> str | None:
    resp = _table().get_item(Key={"PK": _pk(tenant_id), "SK": _SK_DEFAULT_POINTER})
    item = resp.get("Item")
    return item.get("profile_id") if item else None


# ---------------------------------------------------------------------------
# Binding projection (written by the ProjectionRevisionActivated worker)
# ---------------------------------------------------------------------------


def put_binding_projection(
    tenant_id: str,
    projection: BindingProjection,
) -> None:
    """Persist an activated binding projection for the query path to read."""
    _table().put_item(
        Item={
            "PK": _pk(tenant_id),
            "SK": _bindings_sk(projection.projection, projection.revision),
            "entity_type": "BINDING_PROJECTION",
            "tenant_id": tenant_id,
            "projection": projection.projection,
            "revision": projection.revision,
            "manifest_hash": projection.manifest_hash,
            "bindings": [
                {
                    "field_id": b.field_id,
                    "mapping_type": b.mapping_type,
                    "sort_mapping_type": b.sort_mapping_type,
                    "source_path": b.source_path,
                    "normalizer": b.normalizer,
                    "logical_name": b.logical_name,
                    "operations": {op.value: field for op, field in b.operation_fields.items()},
                }
                for b in projection.bindings.values()
            ],
            "updated_at": _now(),
        }
    )


def get_binding_projection(
    tenant_id: str, projection_id: str, revision: int
) -> BindingProjection | None:
    """Read one activated binding projection. A single GetItem on the query path."""
    resp = _table().get_item(
        Key={"PK": _pk(tenant_id), "SK": _bindings_sk(projection_id, revision)}
    )
    item = resp.get("Item")
    if not item:
        return None
    bindings: dict[str, FieldBinding] = {}
    for raw in item.get("bindings") or []:
        ops = {
            Operation(op): field
            for op, field in (raw.get("operations") or {}).items()
            if op in {o.value for o in Operation}
        }
        bindings[raw["field_id"]] = FieldBinding(
            field_id=raw["field_id"],
            projection=item["projection"],
            projection_revision=int(item["revision"]),
            mapping_type=raw.get("mapping_type", "keyword"),
            operation_fields=ops,
            source_path=raw.get("source_path"),
            normalizer=raw.get("normalizer"),
            logical_name=raw.get("logical_name"),
            sort_mapping_type=raw.get("sort_mapping_type"),
        )
    return BindingProjection(
        projection=item["projection"],
        revision=int(item["revision"]),
        manifest_hash=item.get("manifest_hash", ""),
        bindings=bindings,
    )


def latest_binding_projection(tenant_id: str, projection_id: str) -> BindingProjection | None:
    """The highest activated revision for a projection.

    Descending SK scan bounded to this projection's prefix, limit 1 — so adding
    revisions never slows the read path.
    """
    resp = _table().query(
        KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
        ExpressionAttributeValues={
            ":pk": _pk(tenant_id),
            ":sk": f"{_SK_BINDINGS_PREFIX}{projection_id}#",
        },
        ScanIndexForward=False,
        Limit=1,
    )
    items = resp.get("Items") or []
    if not items:
        return None
    return get_binding_projection(tenant_id, projection_id, int(items[0]["revision"]))


def _fusion_from_item(raw: object) -> FusionSettings:
    """Read stored fusion settings, defaulting anything unreadable.

    Every field degrades to its default rather than raising, on the same reasoning as an
    unknown channel ``kind``: a row written by a newer revision — or one hand-edited in
    the console — must not make an entire profile unreadable, because an unreadable
    profile takes every search it serves offline.

    Degrading is safe precisely BECAUSE the publish gates ran first. A value that would
    change retrieval cannot get into a published profile, so what reaches here is either
    valid or corrupt, and defaulting corrupt input is better than failing closed. Note
    what is NOT done: an out-of-range value is not clamped into range. Clamping would
    invent a setting the operator never chose and report nothing.
    """
    if not isinstance(raw, dict):
        return FusionSettings()

    def _enum(cls, key, default):
        value = raw.get(key)
        return cls(value) if value in {member.value for member in cls} else default

    def _int(key, default):
        try:
            return int(raw[key])
        except (KeyError, TypeError, ValueError):
            return default

    weights: dict[str, float] = {}
    for channel_id, weight in (raw.get("channel_weights") or {}).items():
        try:
            weights[str(channel_id)] = float(weight)
        except (TypeError, ValueError):
            # One unreadable weight drops that weight, never the whole map: the other
            # channels were tuned deliberately and dropping them too would silently
            # retune the profile.
            continue

    return FusionSettings(
        strategy=_enum(FusionStrategy, "strategy", FusionStrategy.RRF),
        rrf_k=_int("rrf_k", DEFAULT_RRF_K),
        normalization=_enum(Normalization, "normalization", Normalization.THEORETICAL_MIN_MAX),
        combination=_enum(Combination, "combination", Combination.ARITHMETIC),
        channel_weights=weights,
        depth=_int("depth", DEFAULT_FUSION_DEPTH),
        routing_mode=_enum(RoutingMode, "routing_mode", RoutingMode.REPLACE),
    )


def _rerank_from_item(raw: object) -> RerankSettings:
    """Read stored rerank settings, defaulting anything unreadable.

    Same contract as :func:`_fusion_from_item`, and one addition that matters: an absent
    block reads as DISABLED, which is both the default and the safe direction. A row written
    before this field existed must not start calling a model.
    """
    if not isinstance(raw, dict):
        return RerankSettings()

    def _int(key, default):
        try:
            return int(raw[key])
        except (KeyError, TypeError, ValueError):
            return default

    model_ref = raw.get("model_ref")
    return RerankSettings(
        enabled=bool(raw.get("enabled", False)),
        model_ref=str(model_ref) if model_ref else None,
        depth=_int("depth", DEFAULT_RERANK_DEPTH),
        timeout_ms=_int("timeout_ms", DEFAULT_RERANK_TIMEOUT_MS),
    )

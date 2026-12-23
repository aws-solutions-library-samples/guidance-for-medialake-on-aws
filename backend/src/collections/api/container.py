"""Builds the collection service for a request.

The adapters that hold a connection (DynamoDB resource, OpenSearch client) are created once per
warm container. The service and the tenant-bound repository are cheap and built per request.
Tests replace :data:`service_factory`.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from domain.access import Caller, caller_from_context
from domain.cover_service import CoverService
from domain.favorites_service import FavoritesService
from domain.grants_service import GrantsService
from domain.ports import PrincipalDirectory, TeamRoles, TenantSettings
from domain.services import CollectionService
from domain.types_service import TypeCatalog, TypesService

_cache: dict[str, Any] = {}


def _dynamodb() -> Any:
    if "dynamodb" not in _cache:
        import boto3

        _cache["dynamodb"] = boto3.resource("dynamodb")
    return _cache["dynamodb"]


def _opensearch() -> Any:
    if "opensearch" not in _cache:
        from opensearch_client import get_client

        _cache["opensearch"] = get_client()
    return _cache["opensearch"]


def metadata_validator() -> Any:
    """One validator per warm container, so its compiled-schema cache is shared by every request."""
    if "validator" not in _cache:
        from domain.metadata_validation import MetadataValidator
        from infra.schema_source import SchemaBlockSource

        _cache["validator"] = MetadataValidator(SchemaBlockSource())
    return _cache["validator"]


def build_types_service(tenant_id: str) -> TypesService:
    from infra.aux_repositories import TypeRepository
    from infra.library_policy import LibraryPolicy
    from infra.search_adapters import OpenSearchTypeUsage

    return TypesService(
        TypeRepository(os.environ["COLLECTIONS_TABLE_NAME"], tenant_id, dynamodb=_dynamodb()),
        tenant_id=tenant_id,
        usage=OpenSearchTypeUsage(_opensearch(), os.environ["OPENSEARCH_COLLECTION_INDEX"]),
        validator=metadata_validator(),
        library_enabled=LibraryPolicy(tenant_id).is_type_enabled,
    )


def build_service(tenant_id: str) -> CollectionService:
    from infra.aux_repositories import FavoriteRepository, TypeRepository
    from infra.counts import CountsProvider
    from infra.library_policy import LibraryPolicy
    from infra.metrics import record as record_metric
    from infra.purge_scheduler import GROUP_ENV, SchedulerPurgeScheduler
    from infra.repositories import CollectionRepository
    from infra.search_adapters import (
        OpenSearchCollectionCounter,
        OpenSearchCollectionSearcher,
        OpenSearchSubtreeDepth,
        TableFavoriteLookup,
    )

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    index = os.environ["OPENSEARCH_COLLECTION_INDEX"]
    client = _opensearch()
    resource = _dynamodb()
    library_enabled = LibraryPolicy(tenant_id).is_type_enabled
    return CollectionService(
        CollectionRepository(table, tenant_id, dynamodb=resource),
        tenant_id=tenant_id,
        tenant_wide_allowed=tenant_settings_factory().tenant_wide_grants_allowed(tenant_id),
        # ``collections.max_per_tenant``: the soft quota, read lazily (only a create asks).
        collection_counter=OpenSearchCollectionCounter(client, index),
        max_collections=lambda: tenant_settings_factory().max_collections(tenant_id),
        record_metric=record_metric,
        searcher=OpenSearchCollectionSearcher(client, index),
        subtree_depth=OpenSearchSubtreeDepth(client, index),
        counts=CountsProvider(client, index, os.environ["OPENSEARCH_COLLECTION_ITEMS_INDEX"]),
        # Without the Scheduler settings (a local run) the service logs instead of scheduling.
        scheduler=SchedulerPurgeScheduler.from_env() if os.environ.get(GROUP_ENV) else None,
        types=TypeCatalog(
            TypeRepository(table, tenant_id, dynamodb=resource),
            tenant_id,
            library_enabled=library_enabled,
        ),
        library_enabled=library_enabled,
        metadata_validator=metadata_validator(),
        favorites=TableFavoriteLookup(
            lambda tenant: FavoriteRepository(table, tenant, dynamodb=resource)
        ),
    )


def large_collection_watch(tenant_id: str) -> Any:  # noqa: ARG001
    """The watch on collections past 100000 items. One per warm container (it remembers)."""
    if "size_watch" not in _cache:
        if not os.environ.get("OPENSEARCH_COLLECTION_INDEX"):
            return None  # best effort: no index configured, nothing to watch
        from domain.size_watch import LargeCollectionWatch
        from infra.counts import CountsProvider
        from infra.metrics import record

        counts = CountsProvider(
            _opensearch(),
            os.environ["OPENSEARCH_COLLECTION_INDEX"],
            os.environ["OPENSEARCH_COLLECTION_ITEMS_INDEX"],
        )

        class _Items:
            def item_count(self, tenant: str, collection_id: str) -> int:
                return counts.item_count(tenant, collection_id)

        _cache["size_watch"] = LargeCollectionWatch(_Items(), record)
    return _cache["size_watch"]


def build_tenant_settings() -> TenantSettings:
    """The tenant settings reader. One per warm container: it keeps the 60 s cache."""
    if "tenant_settings" not in _cache:
        from infra.tenant_settings import TenantsApiSettings

        _cache["tenant_settings"] = TenantsApiSettings()
    return _cache["tenant_settings"]


def build_team_roles() -> TeamRoles:
    """One role lookup per request: it caches its answers for the request only."""
    from infra.team_roles import TeamsApiRoles

    return TeamsApiRoles()


def build_directory() -> PrincipalDirectory:
    from infra.directory_client import SignedPrincipalDirectory

    return SignedPrincipalDirectory()


#: ``(tenant_id) -> CollectionService``. Replaced in tests.
service_factory: Callable[[str], CollectionService] = build_service
#: The tenant settings Collections obeys, read through the Tenants API (Collections never
#: reads the tenant's config table). Replaced in tests.
tenant_settings_factory: Callable[[], TenantSettings] = build_tenant_settings
#: The Teams role lookup, built per request. Replaced in tests.
team_roles_factory: Callable[[], TeamRoles | None] = build_team_roles
#: The users and teams directory. Replaced in tests.
directory_factory: Callable[[], PrincipalDirectory] = build_directory


def team_roles_for(ctx: Any) -> dict[str, str]:
    """The caller's role in each team of their claims; ``member`` where it cannot be resolved."""
    from domain.access import resolve_team_roles

    return resolve_team_roles(
        team_roles_factory(),
        getattr(ctx, "tenant_id", "") or "",
        getattr(ctx, "user_id", "") or "",
        [t for t in (getattr(ctx, "teams", None) or []) if isinstance(t, str)],
    )


#: ``(tenant_id) -> TypesService``. Replaced in tests.
types_service_factory: Callable[[str], TypesService] = build_types_service


def service_for(ctx: Any) -> tuple[CollectionService, Caller]:
    """The service and the caller of a request context."""
    return service_factory(ctx.tenant_id), caller_from_context(ctx, team_roles_factory())


def grants_service_for(ctx: Any) -> tuple[GrantsService, Caller]:
    """The grants service and the caller of a request context."""
    service, caller = service_for(ctx)
    return GrantsService(service, tenant_id=ctx.tenant_id, directory=directory_factory()), caller


def build_cover_service(tenant_id: str) -> CoverService:
    """The cover use cases of one tenant: rows, the Display bucket and the Assets resolve route."""
    from domain.cover_service import CoverService
    from infra.cover_adapters import (
        AssetsResolveClient,
        DisplayBucketImages,
        DisplayBucketReclaimer,
    )
    from infra.repositories import CollectionRepository

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    bucket = os.environ["DISPLAY_BUCKET"]
    return CoverService(
        service_factory(tenant_id),
        CollectionRepository(table, tenant_id, dynamodb=_dynamodb()),
        tenant_id=tenant_id,
        assets=AssetsResolveClient(),
        images=DisplayBucketImages(bucket),
        reclaimer=DisplayBucketReclaimer(bucket),
    )


def build_favorites_service(tenant_id: str) -> FavoritesService:
    from domain.favorites_service import FavoritesService
    from infra.aux_repositories import FavoriteRepository

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    return FavoritesService(
        service_factory(tenant_id),
        FavoriteRepository(table, tenant_id, dynamodb=_dynamodb()),
        tenant_id=tenant_id,
    )


#: ``(tenant_id) -> CoverService`` and ``-> FavoritesService``. Replaced in tests.
cover_service_factory: Callable[[str], CoverService] = build_cover_service
favorites_service_factory: Callable[[str], FavoritesService] = build_favorites_service


def cover_service_for(ctx: Any) -> tuple[CoverService, Caller]:
    return cover_service_factory(ctx.tenant_id), request_caller(ctx)


def favorites_service_for(ctx: Any) -> tuple[FavoritesService, Caller]:
    return favorites_service_factory(ctx.tenant_id), request_caller(ctx)


def request_caller(ctx: Any) -> Caller:
    """The caller of a request. A service or API-key principal has no user id: it acts under its
    principal identity, which no grant names, so only the tenant admin permission opens a
    collection to it."""
    caller = caller_from_context(ctx, team_roles_factory())
    kind = getattr(ctx, "principal_type", "user")
    if not caller.user_id and kind in ("service", "api_key"):
        principal = getattr(ctx, "principal_id", "")
        if principal:
            return replace(caller, user_id=f"{kind}:{principal}")
    return caller

"""Builds the item service for a request. The one place the item routes touch AWS.

Routes call :func:`service_for` and :func:`caller_from_context` through this module, so a test
replaces either one without a table or an index.
"""

from __future__ import annotations

import os
from typing import Any

import container
from domain.access import CALLER_SERVICE, CALLER_USER
from domain.access import caller_from_context as access_caller
from domain.auto_cover import AutoCoverRecomputer, SearcherHead
from domain.item_access import Caller, ItemAccess
from domain.items_service import ItemsService
from domain.type_rules import CollectionTypeRules
from domain.types_service import TypeCatalog
from infra.assets_gateway import AssetsMediaTypes
from infra.aux_repositories import TypeRepository
from infra.collection_reader import RepositoryCollectionReader
from infra.item_repository import ItemRepository
from infra.items_search import OpenSearchItemSearcher
from infra.reference_gateway import ReferenceGateway
from infra.repositories import CollectionRepository

from shared_utilities.request_context import RequestContext

#: Permission that makes the caller a tenant admin for collection access (T2.5).
ADMIN_PERMISSION = "collections:admin"

_client: Any = None


def _opensearch() -> Any:
    """One client per warm container."""
    global _client
    if _client is None:
        from opensearch_client import get_client

        _client = get_client()
    return _client


def caller_from_context(ctx: RequestContext) -> Caller:
    """The caller of this request.

    The request context lists a user's teams without their roles. Each role comes from the
    Teams service (see :func:`container.team_roles_for`) and is ``member`` when it cannot be
    resolved, so a failed lookup never raises a caller's level.
    """
    # A pipeline node acting as its run-as team or as itself (design: pipeline-run-as):
    # one rule, in ``domain.access``, says who that is for every Collections route.
    pipeline = access_caller(ctx)
    if pipeline.kind != CALLER_USER:
        return Caller(
            user_id=pipeline.user_id,
            tenant_id=pipeline.tenant_id,
            team_roles=dict(pipeline.team_roles),
            is_service=pipeline.kind == CALLER_SERVICE,
        )
    return Caller(
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        is_tenant_admin=ctx.has_permission(ADMIN_PERMISSION),
        team_roles=container.team_roles_for(ctx),
    )


def service_for(ctx: RequestContext) -> ItemsService:
    table = os.environ["COLLECTIONS_TABLE_NAME"]
    collections = CollectionRepository(table, ctx.tenant_id)
    reader = RepositoryCollectionReader(
        collections,
        tenant_wide_allowed=lambda: container.tenant_settings_factory().tenant_wide_grants_allowed(
            ctx.tenant_id
        ),
    )
    items = ItemRepository(table, ctx.tenant_id)
    searcher = OpenSearchItemSearcher(
        _opensearch(), os.environ["OPENSEARCH_COLLECTION_ITEMS_INDEX"]
    )
    assets = AssetsMediaTypes()
    return ItemsService(
        items,
        ItemAccess(reader),
        searcher,
        references=ReferenceGateway(assets),
        size_watch=container.large_collection_watch(ctx.tenant_id),
        auto_cover=AutoCoverRecomputer(SearcherHead(searcher), collections),
        type_rules=CollectionTypeRules(
            tenant_id=ctx.tenant_id,
            collections=collections,
            types=TypeCatalog(TypeRepository(table, ctx.tenant_id), ctx.tenant_id),
            media=assets,
            owner_refs=items,
        ),
    )

"""DynamoDB repository for VECTOR_ROUTE records — Config table, single-table design.

The read path that matters is :meth:`VectorRouteRepository.resolve`: a
``begins_with`` on the GSI1 sort key, whose ``SEL#`` prefix is ordered coarse to
fine so one index answers four query specificities. That is why a selector *gap* is
rejected rather than filtered around — a ``FilterExpression`` faking the gap turns a
key lookup into a partition scan, and the cost arrives silently at whatever scale
the tenant reaches.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.vector_route import (
    RouteAmbiguousError,
    RouteNotFoundError,
    RouteStatus,
    VectorRoute,
)
from infra.vector_keys import (
    route_alias_sk,
    route_gsi1pk,
    route_gsi1sk,
    route_pk,
    route_selector_prefix,
    route_sk,
)

from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys
from shared_utilities.exceptions import ConflictError, NotFoundError
from shared_utilities.pagination import decode_cursor, encode_cursor

logger = Logger(child=True)

__all__ = ["VectorRouteRepository"]

#: Lazily-created resource — see :func:`_resource`.
_dynamodb: Any = None


def _resource():
    """Lazily create the DynamoDB resource, once per execution context.

    Deliberately NOT a module-level ``boto3.resource(...)`` call. That binds
    credentials at *import* time, which breaks under ``moto``: the resource is
    created before ``mock_aws`` patches anything, so every call fails with
    ``UnrecognizedClientException``. That is exactly why the sibling
    ``infra/repositories.py`` cannot be exercised against a mocked table.

    The ``Table`` handle itself is built per repository instance — it is a cheap
    local object with no network cost, and caching it by name across contexts is
    what would leak a stale, wrongly-bound table between tests.
    """
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


_ENTITY_TYPE = "VECTOR_ROUTE"
_EXTRA_KEYS = frozenset({"tenant_id", "entity_type", "ttl"})
_DISABLE_TTL_DAYS = 90

#: Page size for resolution.
#:
#: A selector prefix matches at most a handful of routes by construction (the
#: 4-part form matches exactly one, per invariant 4), so this is a safety bound
#: rather than a paging mechanism. If a resolve ever fills it, the registry is
#: wrong in a way ambiguity detection should surface — which it will, loudly.
_RESOLVE_LIMIT = 25


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class VectorRouteRepository:
    """Reads and writes VECTOR_ROUTE records for one tenant at a time."""

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ["CONFIG_TABLE_NAME"]
        self._table = _resource().Table(self._table_name)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def put_route(self, route: VectorRoute, *, tenant_id: str) -> VectorRoute:
        """Insert a new route record.

        Raises:
            ConflictError: A record with this ``route_id`` already exists.
        """
        item = self._item(route, tenant_id=tenant_id)
        # Route row + alias reservation in ONE transaction. The alias is the
        # data-plane address (``/vector-routes/{alias}/vectors``) and find_by_alias
        # refuses to resolve when two ACTIVE routes share one, so a second create
        # with the same alias used to return 201 and break every write through it.
        transact = [
            {
                "Put": {
                    "TableName": self._table.table_name,
                    "Item": floats_to_decimal(item),
                    "ConditionExpression": "attribute_not_exists(PK) AND attribute_not_exists(SK)",
                }
            }
        ]
        if route.status == RouteStatus.ACTIVE.value:
            transact.append(self._alias_claim(tenant_id, route))
        try:
            self._table.meta.client.transact_write_items(TransactItems=transact)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "TransactionCanceledException":
                reasons = exc.response.get("CancellationReasons") or []
                codes = [str(r.get("Code") or "") for r in reasons]
                if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                    raise ConflictError(
                        f"vector route alias {route.alias!r} is already held by an active "
                        "route; an alias must identify exactly one route"
                    ) from exc
                if codes and codes[0] == "ConditionalCheckFailed":
                    raise ConflictError(
                        f"vector route {route.route_id!r} already exists for tenant {tenant_id!r}"
                    ) from exc
            raise

        logger.info("Created vector route", extra={"alias": route.alias})
        return self.get_route(tenant_id, route.route_id)

    def _alias_claim(self, tenant_id: str, route: VectorRoute) -> dict[str, Any]:
        """TransactWriteItems ``Put`` reserving ``route.alias`` for ``route.route_id``."""
        return {
            "Put": {
                "TableName": self._table.table_name,
                "Item": {
                    "PK": route_pk(tenant_id),
                    "SK": route_alias_sk(route.alias),
                    "entity_type": "VECTOR_ROUTE_ALIAS",
                    "tenant_id": tenant_id,
                    "alias": route.alias,
                    "route_id": route.route_id,
                    "updated_at": _now(),
                },
                # Free, or already ours (an idempotent re-enable of the same route).
                "ConditionExpression": "attribute_not_exists(SK) OR route_id = :rid",
                "ExpressionAttributeValues": {":rid": route.route_id},
            }
        }

    def _alias_release(self, tenant_id: str, route: VectorRoute) -> dict[str, Any]:
        """TransactWriteItems ``Delete`` of the alias row if this route holds it."""
        return {
            "Delete": {
                "TableName": self._table.table_name,
                "Key": {"PK": route_pk(tenant_id), "SK": route_alias_sk(route.alias)},
                "ConditionExpression": "attribute_not_exists(SK) OR route_id = :rid",
                "ExpressionAttributeValues": {":rid": route.route_id},
            }
        }

    def upsert_system_route(self, route: VectorRoute, *, tenant_id: str) -> bool:
        """Seed a system route, preserving any operator edit.

        Same ``attribute_not_exists(PK) OR version = 1`` guard as the index seeder:
        the seeder runs on every deploy, so without it a redeploy would silently
        revert a repoint an operator made by hand — and the Custom Resource would
        report success either way.

        Returns:
            True when written, False when skipped because the record had advanced.
        """
        try:
            self._table.put_item(
                Item=floats_to_decimal(self._item(route, tenant_id=tenant_id)),
                ConditionExpression="attribute_not_exists(PK) OR #ver = :one",
                ExpressionAttributeNames={"#ver": "version"},
                ExpressionAttributeValues={":one": 1},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info(
                    "Skipped seeded vector route — record has advanced past version 1",
                    extra={"alias": route.alias},
                )
                return False
            raise
        return True

    def replace_targets(
        self,
        tenant_id: str,
        route_id: str,
        *,
        targets: list[dict[str, Any]],
        write_index_id: str | None,
        query_strategy: str,
        expected_version: int,
        updated_by: str | None = None,
    ) -> VectorRoute:
        """Repoint a route — the cutover primitive.

        All three of ``targets``, ``write_index_id`` and ``query_strategy`` move in
        **one** write, because they are one decision. Repointing targets in a
        separate call from ``write_index_id`` leaves a window where the route names a
        write target that is no longer in its target list, and a writer arriving in
        that window has nowhere valid to go.

        The result is re-validated through ``VectorRoute``, so a repoint that would
        break invariant 2 (a write target that cannot be written) or the
        single-strategy rule fails here rather than at the next write.

        Raises:
            ConflictError: ``expected_version`` did not match.
            NotFoundError: No such record.
        """
        return self._guarded_update(
            tenant_id,
            route_id,
            update_expression=(
                "SET #targets = :targets, #wid = :wid, #strategy = :strategy, "
                "#updated_at = :updated_at, #ver = #ver + :one"
                + (", #updated_by = :updated_by" if updated_by is not None else "")
            ),
            names={
                "#targets": "targets",
                "#wid": "write_index_id",
                "#strategy": "query_strategy",
                "#updated_at": "updated_at",
                "#ver": "version",
                **({"#updated_by": "updated_by"} if updated_by is not None else {}),
            },
            values={
                ":targets": targets,
                ":wid": write_index_id,
                ":strategy": query_strategy,
                ":updated_at": _now(),
                ":one": 1,
                ":expected_ver": expected_version,
                **({":updated_by": updated_by} if updated_by is not None else {}),
            },
        )

    def set_status(
        self,
        tenant_id: str,
        route_id: str,
        status: str,
        *,
        expected_version: int,
        updated_by: str | None = None,
    ) -> VectorRoute:
        """Enable or disable a route.

        A disabled route is skipped by :meth:`resolve`, which is how a route is
        taken out of service without destroying the mapping — the addresses it named
        stay readable, so "what did this used to point at?" remains answerable.
        """
        extra: dict[str, Any] = {}
        if status == RouteStatus.DISABLED.value:
            extra["ttl"] = int(time.time()) + _DISABLE_TTL_DAYS * 86_400

        parts = ["#st = :status", "#updated_at = :updated_at", "#ver = #ver + :one"]
        names = {"#st": "status", "#updated_at": "updated_at", "#ver": "version"}
        values: dict[str, Any] = {
            ":status": status,
            ":updated_at": _now(),
            ":one": 1,
            ":expected_ver": expected_version,
        }
        if updated_by is not None:
            parts.append("#updated_by = :updated_by")
            names["#updated_by"] = "updated_by"
            values[":updated_by"] = updated_by
        for key, value in extra.items():
            parts.append(f"#{key} = :{key}")
            names[f"#{key}"] = key
            values[f":{key}"] = value

        # The alias reservation travels with the status: disabling releases
        # it so another route may take the alias; re-enabling must win it back, and
        # fails with 409 if a different active route holds it meanwhile.
        route = self.get_route(tenant_id, route_id)
        side_effect: dict[str, Any] | None = None
        if status == RouteStatus.DISABLED.value:
            side_effect = self._alias_release(tenant_id, route)
        elif status == RouteStatus.ACTIVE.value:
            side_effect = self._alias_claim(tenant_id, route)

        return self._guarded_update(
            tenant_id,
            route_id,
            update_expression="SET " + ", ".join(parts),
            names=names,
            values=values,
            side_effect=side_effect,
            side_effect_conflict=(
                f"vector route alias {route.alias!r} is held by another active route; "
                "disable it before re-enabling this one"
            ),
        )

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get_route(self, tenant_id: str, route_id: str) -> VectorRoute:
        """Fetch one route record.

        Raises:
            NotFoundError: No such record.
        """
        response = self._table.get_item(Key={"PK": route_pk(tenant_id), "SK": route_sk(route_id)})
        item = response.get("Item")
        if not item:
            raise NotFoundError(f"vector route {route_id!r} not found for tenant {tenant_id!r}")
        return VectorRoute.model_validate(strip_dynamo_keys(item, extra_keys=_EXTRA_KEYS))

    def list_routes(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[VectorRoute], str | None]:
        """List a tenant's routes.

        Returns:
            ``(records, next_cursor)``.
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "ExpressionAttributeValues": {
                ":pk": route_pk(tenant_id),
                ":sk": "VECTOR_ROUTE#",
            },
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        response = self._table.query(**kwargs)
        records = [
            VectorRoute.model_validate(strip_dynamo_keys(item, extra_keys=_EXTRA_KEYS))
            for item in response.get("Items", [])
        ]
        return records, encode_cursor(response.get("LastEvaluatedKey"))

    def find_by_alias(self, tenant_id: str, alias: str) -> VectorRoute:
        """The single ACTIVE route with this logical alias.

        The alias is what writers address (``POST /vector-routes/{alias}/vectors``),
        and now that physical names are generic it is the only semantic surface in
        the plane — so it has to be resolvable without knowing a ``route_id``.

        Implemented as a Query over the tenant's route partition with a filter, not
        a GSI. Routes are control-plane-sized (tens per tenant, one per logical
        capability), so the partition scan is bounded by a number an operator
        chooses, and a third GSI to index a field this small would cost more in
        write amplification on every route edit than it saves here. If a tenant ever
        has thousands of routes, this is the line that should change.

        Disabled routes are excluded: a disabled route is one that must not accept
        writes, and returning it here would push that decision onto every caller.

        Args:
            tenant_id: Owning tenant.
            alias: The logical alias.

        Returns:
            The matching route.

        Raises:
            RouteNotFoundError: No active route carries this alias.
            RouteAmbiguousError: More than one does — a registry mistake that must
                not be resolved by write order.
        """
        wanted = str(alias or "").strip()
        if not wanted:
            raise RouteNotFoundError("an alias is required to resolve a route")

        matches: list[VectorRoute] = []
        cursor: str | None = None
        while True:
            page, cursor = self.list_routes(tenant_id, limit=100, cursor=cursor)
            matches.extend(
                route
                for route in page
                if route.alias == wanted and route.status == RouteStatus.ACTIVE.value
            )
            if not cursor:
                break

        if not matches:
            raise RouteNotFoundError(
                f"no active vector route with alias {wanted!r}; declare one or use an "
                "existing alias"
            )
        if len(matches) > 1:
            raise RouteAmbiguousError(
                f"{len(matches)} active vector routes share the alias {wanted!r}: "
                f"{sorted(r.route_id for r in matches)}. An alias must identify one "
                "route; disable the duplicates."
            )
        return matches[0]

    def find_by_selector(
        self,
        tenant_id: str,
        *,
        modality: str,
        representation: str | None = None,
        granularity: str | None = None,
        dimension: int | None = None,
        embedding_space: str | None = None,
    ) -> list[VectorRoute]:
        """Every ACTIVE route whose selector starts with the supplied components.

        A single GSI1 ``begins_with``. Components must be supplied left to right;
        :func:`infra.vector_keys.route_selector_prefix` raises on a gap.

        Args:
            tenant_id: Owning tenant.
            modality: Required.
            representation: Optional; required if ``granularity`` is given.
            granularity: Optional; required if ``dimension`` is given.
            dimension: Optional; most specific.

        Returns:
            Matching active routes, possibly empty.

        Raises:
            ValueError: The selector has a gap.
        """
        prefix = route_selector_prefix(modality, representation, granularity, dimension)
        # Paginate. ``Limit`` bounds items the GSI EVALUATES, before the
        # status filter — and retired routes stay in the index, so once a
        # selector prefix accumulated 25 rows the active ones beyond them were
        # invisible to resolution. ``_RESOLVE_LIMIT`` now bounds ACTIVE routes
        # collected, which is what it was always meant to mean.
        params: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": "GSI1PK = :gsi1pk AND begins_with(GSI1SK, :prefix)",
            "FilterExpression": "#st = :active",
            "ExpressionAttributeNames": {"#st": "status"},
            "ExpressionAttributeValues": {
                ":gsi1pk": route_gsi1pk(tenant_id),
                ":prefix": prefix,
                ":active": RouteStatus.ACTIVE.value,
            },
        }
        routes: list[VectorRoute] = []
        while len(routes) < _RESOLVE_LIMIT:
            response = self._table.query(**params)
            routes.extend(
                VectorRoute.model_validate(strip_dynamo_keys(item, extra_keys=_EXTRA_KEYS))
                for item in response.get("Items", [])
            )
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            params["ExclusiveStartKey"] = last_key
        routes = routes[:_RESOLVE_LIMIT]
        # The model space is not a sort-key component (adding one would re-key every
        # route already written), so it narrows what the key found. That is a filter
        # over at most `_RESOLVE_LIMIT` items the GSI already selected, never a scan.
        if embedding_space is not None:
            routes = [r for r in routes if r.embedding_space == embedding_space]
        return routes

    def resolve(
        self,
        tenant_id: str,
        *,
        modality: str,
        representation: str | None = None,
        granularity: str | None = None,
        dimension: int | None = None,
        embedding_space: str | None = None,
    ) -> VectorRoute:
        """Resolve a selector to exactly one route.

        Deliberately **raises on ambiguity rather than tie-breaking.** The behaviour
        this replaces sorted on ``(not is_default, not is_system, created_at)`` and
        took the first, which resolves a registry mistake by *write order* — so
        nobody learns the registry is ambiguous until vectors are already in the
        wrong graph. A 409 naming every candidate is strictly better than a coin
        flip that looks like success.

        Nothing is substituted for a near miss either: a broader selector would
        return a route to a different vector space, and its neighbours would look
        plausible.

        Args:
            tenant_id: Owning tenant.
            modality: Required.
            representation: Optional; required if ``granularity`` is given.
            granularity: Optional; required if ``dimension`` is given.
            dimension: Optional; when given, resolution is exact and needs no
                default.

        Returns:
            The single matching route.

        Raises:
            ValueError: The selector has a gap.
            RouteNotFoundError: Nothing matched (→ 404).
            RouteAmbiguousError: Several matched with no single default (→ 409).
        """
        supplied = {
            key: value
            for key, value in (
                ("modality", modality),
                ("representation", representation),
                ("granularity", granularity),
                ("dimension", dimension),
                ("embedding_space", embedding_space),
            )
            if value is not None
        }

        candidates = self.find_by_selector(
            tenant_id,
            modality=modality,
            representation=representation,
            granularity=granularity,
            dimension=dimension,
            embedding_space=embedding_space,
        )

        if not candidates:
            raise RouteNotFoundError(
                f"no active vector route matches {supplied} for tenant {tenant_id!r}. "
                "Nothing is substituted for a near miss: a different index would return "
                "plausible, wrong neighbours."
            )
        if len(candidates) == 1:
            return candidates[0]

        defaults = [route for route in candidates if route.is_default]
        if len(defaults) == 1:
            return defaults[0]

        detail = ", ".join(
            f"{r.alias} (dim={r.dimension}, space={r.embedding_space}, default={r.is_default})"
            for r in candidates
        )
        raise RouteAmbiguousError(
            f"selector {supplied} matches {len(candidates)} active routes with "
            f"{len(defaults)} defaults: {detail}. Supply `dimension` to disambiguate, or "
            "fix the registry — picking one by write order would put vectors in the "
            "wrong graph."
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _item(self, route: VectorRoute, *, tenant_id: str) -> dict[str, Any]:
        """Render a route as a DynamoDB item."""
        now = _now()
        item = route.model_dump(exclude_none=True)
        # `write_index_id: None` is MEANINGFUL — it marks a read-only query view — so
        # it must survive `exclude_none`. Re-added explicitly rather than dropping
        # exclude_none, because every other None on this model is genuinely absent.
        item["write_index_id"] = route.write_index_id
        item.update(
            {
                "PK": route_pk(tenant_id),
                "SK": route_sk(route.route_id),
                "GSI1PK": route_gsi1pk(tenant_id),
                "GSI1SK": route_gsi1sk(
                    route.modality,
                    route.representation,
                    route.granularity,
                    route.dimension,
                    route.route_id,
                ),
                "tenant_id": tenant_id,
                "entity_type": _ENTITY_TYPE,
                "version": 1,
                "created_at": route.created_at or now,
                "created_by": route.created_by or "system",
                "updated_at": now,
            }
        )
        return item

    def _guarded_update(
        self,
        tenant_id: str,
        route_id: str,
        *,
        update_expression: str,
        names: dict[str, str],
        values: dict[str, Any],
        side_effect: dict[str, Any] | None = None,
        side_effect_conflict: str = "",
    ) -> VectorRoute:
        """Apply an optimistic-concurrency-guarded update.

        With ``side_effect`` (a TransactWriteItems item) the update and the side
        effect commit together; a failed side-effect condition raises
        ``ConflictError(side_effect_conflict)``.
        """
        key = {"PK": route_pk(tenant_id), "SK": route_sk(route_id)}
        condition = "attribute_exists(PK) AND #ver = :expected_ver"
        if side_effect is None:
            try:
                response = self._table.update_item(
                    Key=key,
                    UpdateExpression=update_expression,
                    ConditionExpression=condition,
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=floats_to_decimal(values),
                    ReturnValues="ALL_NEW",
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                self._raise_version_conflict(tenant_id, route_id, values)
            return VectorRoute.model_validate(
                strip_dynamo_keys(response["Attributes"], extra_keys=_EXTRA_KEYS)
            )

        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self._table.table_name,
                            "Key": key,
                            "UpdateExpression": update_expression,
                            "ConditionExpression": condition,
                            "ExpressionAttributeNames": names,
                            "ExpressionAttributeValues": floats_to_decimal(values),
                        }
                    },
                    side_effect,
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = [
                str(r.get("Code") or "") for r in exc.response.get("CancellationReasons") or []
            ]
            if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                raise ConflictError(side_effect_conflict) from exc
            if codes and codes[0] == "ConditionalCheckFailed":
                self._raise_version_conflict(tenant_id, route_id, values)
            raise
        return self.get_route(tenant_id, route_id)

    def _raise_version_conflict(self, tenant_id: str, route_id: str, values: dict[str, Any]):
        current = self.get_route(tenant_id, route_id)  # raises NotFoundError
        raise ConflictError(
            f"vector route {route_id!r} version conflict (expected "
            f"{values[':expected_ver']}, current {current.version})"
        )

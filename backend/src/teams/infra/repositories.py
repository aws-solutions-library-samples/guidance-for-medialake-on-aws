"""Teams Service repository — DynamoDB operations for team entities.

Key patterns (single-table design with tenant isolation):
    Team metadata:  PK=TENANT#{t}#TEAM#{id}  SK=METADATA
    Team member:    PK=TENANT#{t}#TEAM#{id}  SK=MEMBER#{userId}
    GSI1 (list):    GSI1PK=TENANT#{t}#TEAMS  GSI1SK=TEAM#{id}
    Member's teams: PK=TENANT#{t}#USER#{userId}  SK=TEAMS  (``team_ids``: string set)
                    GSI1PK=TENANT#{t}#USER_TEAMS  GSI1SK=USER#{userId}

The member's-teams row is a projection: the ids of the user's ACTIVE teams in
this tenant. Pre-token reads it to build the token, so it is written in the
same transaction as every member row change, and a soft-deleted team is
removed from it (and put back on restore).

Business-attribute keys on DynamoDB items are snake_case. Structural keys
(``PK``, ``SK``, ``GSI{1..5}PK``, ``GSI{1..5}SK``) are preserved UPPERCASE.
AWS SDK parameter names remain in their native PascalCase.
"""

import base64
import contextlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger

try:
    from domain.models import (  # type: ignore[import-not-found]
        TeamMember,
        TeamMetadata,
        get_current_timestamp,
    )
except (ModuleNotFoundError, ImportError):
    from domain.models import TeamMember, TeamMetadata, get_current_timestamp

import boto3
from botocore.exceptions import ClientError

from shared_utilities.exceptions import ConflictError, NotFoundError

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations
_dynamodb = boto3.resource("dynamodb")

# Soft delete retention period in days
SOFT_DELETE_RETENTION_DAYS = 90

# Key prefixes
_TENANT_PREFIX = "TENANT#"
_TEAM_PREFIX = "TEAM#"
_USER_PREFIX = "USER#"
_MEMBER_PREFIX = "MEMBER#"
_ADMIN_PREFIX = "ADMIN#"  # per-team admin grant (ABAC)
_METADATA_SK = "METADATA"
_GSI1_TEAMS_PREFIX = "TEAMS"
_USER_TEAMS_SK = "TEAMS"
_GSI1_USER_TEAMS = "USER_TEAMS"


def _tenant_pk(tenant_id: str) -> str:
    return f"{_TENANT_PREFIX}{tenant_id}"


def _team_pk(tenant_id: str, team_id: str) -> str:
    return f"{_tenant_pk(tenant_id)}#{_TEAM_PREFIX}{team_id}"


def _team_keys(tenant_id: str, team_id: str) -> tuple[str, str]:
    return _team_pk(tenant_id, team_id), _METADATA_SK


def _team_member_keys(tenant_id: str, team_id: str, user_id: str) -> tuple[str, str]:
    return _team_pk(tenant_id, team_id), f"{_MEMBER_PREFIX}{user_id}"


def user_teams_key(tenant_id: str, user_id: str) -> dict[str, str]:
    """Key of the user's member's-teams projection row in this tenant."""
    return {"PK": f"{_tenant_pk(tenant_id)}#{_USER_PREFIX}{user_id}", "SK": _USER_TEAMS_SK}


def _team_gsi1_keys(tenant_id: str, team_id: str) -> tuple[str, str]:
    return (
        f"{_tenant_pk(tenant_id)}#{_GSI1_TEAMS_PREFIX}",
        f"{_TEAM_PREFIX}{team_id}",
    )


class TeamsRepository:
    """DynamoDB repository for team data with tenant isolation."""

    def __init__(
        self,
        table_name: str,
        tenant_id: str,
        dynamodb_resource: Any = None,
    ) -> None:
        self.table_name = table_name
        self.tenant_id = tenant_id
        self._dynamodb = dynamodb_resource
        self._table = None

    @property
    def table(self) -> Any:
        """Lazy-load DynamoDB table."""
        if self._table is None:
            if self._dynamodb is None:
                self._dynamodb = _dynamodb
            self._table = self._dynamodb.Table(self.table_name)
        return self._table

    @property
    def _client(self) -> Any:
        """The table resource's client for ``transact_write_items``.

        A resource-created client carries boto3's DynamoDB document transforms,
        so transaction items take PLAIN Python values (not ``{"N": "1"}`` maps).
        """
        return self.table.meta.client

    @staticmethod
    def _encode_cursor(last_key: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    def create_team(self, team: TeamMetadata, user_id: str) -> TeamMetadata:
        """Create a new team in DynamoDB."""
        pk, sk = _team_keys(self.tenant_id, team.team_id)
        gsi1pk, gsi1sk = _team_gsi1_keys(self.tenant_id, team.team_id)
        timestamp = get_current_timestamp()

        team.tenant_id = self.tenant_id
        team.created_at = timestamp
        team.created_by = user_id
        team.updated_at = timestamp
        team.updated_by = user_id
        team.version = 1

        item = {
            "PK": pk,
            "SK": sk,
            "GSI1PK": gsi1pk,
            "GSI1SK": gsi1sk,
            **team.model_dump(mode="json", exclude_none=True),
        }

        try:
            self.table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK)",
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException as e:
            raise ConflictError(f"Team '{team.team_id}' already exists") from e

        return team

    def get_team(self, team_id: str) -> TeamMetadata | None:
        """Get team by ID."""
        pk, sk = _team_keys(self.tenant_id, team_id)
        result = self.table.get_item(Key={"PK": pk, "SK": sk})
        item = result.get("Item")
        if not item:
            return None
        return TeamMetadata.model_validate(item)

    def update_team(
        self,
        team_id: str,
        updates: dict[str, Any],
        user_id: str,
        expected_version: int | None = None,
    ) -> TeamMetadata:
        """Update team metadata with optimistic locking.

        ``updates`` keys are snake_case DynamoDB attribute names.
        """
        pk, sk = _team_keys(self.tenant_id, team_id)
        timestamp = get_current_timestamp()

        update_parts = [
            "#updated_at = :updated_at",
            "#updated_by = :updated_by",
            "#version = #version + :one",
        ]
        expr_names = {
            "#updated_at": "updated_at",
            "#updated_by": "updated_by",
            "#version": "version",
        }
        expr_values: dict[str, Any] = {
            ":updated_at": timestamp,
            ":updated_by": user_id,
            ":one": 1,
        }

        for key, value in updates.items():
            if value is not None:
                attr_name = f"#{key}"
                attr_value = f":{key}"
                update_parts.append(f"{attr_name} = {attr_value}")
                expr_names[attr_name] = key
                expr_values[attr_value] = value

        update_expr = "SET " + ", ".join(update_parts)

        condition = "attribute_exists(PK)"
        if expected_version is not None:
            condition += " AND #version = :expected_version"
            expr_values[":expected_version"] = expected_version

        try:
            result = self.table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=update_expr,
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ConditionExpression=condition,
                ReturnValues="ALL_NEW",
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException as e:
            raise NotFoundError(f"Team '{team_id}' not found or version mismatch") from e

        return TeamMetadata.model_validate(result["Attributes"])

    # ------------------------------------------------------------------
    # Member's-teams projection (read by pre-token)
    # ------------------------------------------------------------------

    def _user_teams_update(self, user_id: str, team_id: str, *, add: bool) -> dict[str, Any]:
        """A transaction ``Update`` adding or removing one team id."""
        return {
            "Update": {
                "TableName": self.table_name,
                "Key": user_teams_key(self.tenant_id, user_id),
                "UpdateExpression": (
                    f"{'ADD' if add else 'DELETE'} #ids :ids "
                    "SET GSI1PK = :g1pk, GSI1SK = :g1sk, #tenant = :tenant, #user = :user"
                ),
                "ExpressionAttributeNames": {
                    "#ids": "team_ids",
                    "#tenant": "tenant_id",
                    "#user": "user_id",
                },
                "ExpressionAttributeValues": {
                    ":ids": {team_id},
                    ":g1pk": f"{_tenant_pk(self.tenant_id)}#{_GSI1_USER_TEAMS}",
                    ":g1sk": f"{_USER_PREFIX}{user_id}",
                    ":tenant": self.tenant_id,
                    ":user": user_id,
                },
            }
        }

    def _set_team_in_user_teams(self, user_id: str, team_id: str, *, add: bool) -> None:
        update = self._user_teams_update(user_id, team_id, add=add)["Update"]
        update.pop("TableName")
        self.table.update_item(**update)

    def _all_member_ids(self, team_id: str) -> list[str]:
        ids: list[str] = []
        next_token: str | None = None
        while True:
            members, next_token = self.list_members(team_id, limit=100, next_token=next_token)
            ids.extend(m.user_id for m in members)
            if not next_token:
                return ids

    def list_user_team_ids(self, user_id: str) -> list[str]:
        """The user's active team ids in this tenant (sorted)."""
        item = self.table.get_item(
            Key=user_teams_key(self.tenant_id, user_id), ConsistentRead=True
        ).get("Item")
        return sorted((item or {}).get("team_ids") or [])

    def soft_delete_team(self, team_id: str, user_id: str) -> TeamMetadata:
        """Soft delete a team with scheduled purge."""
        timestamp = get_current_timestamp()
        purge_at = (
            (datetime.now(UTC) + timedelta(days=SOFT_DELETE_RETENTION_DAYS))
            .isoformat()
            .replace("+00:00", "Z")
        )
        ttl = int((datetime.now(UTC) + timedelta(days=SOFT_DELETE_RETENTION_DAYS)).timestamp())

        updates = {
            "status": "deleted",
            "deleted_at": timestamp,
            "deleted_by": user_id,
            "scheduled_purge_at": purge_at,
            "ttl": ttl,
        }
        deleted = self.update_team(team_id, updates, user_id)
        # A deleted team grants nothing: take it out of every member's
        # projection. The member rows stay, so a restore can put it back.
        for member_id in self._all_member_ids(team_id):
            self._set_team_in_user_teams(member_id, team_id, add=False)
        return deleted

    def restore_team(self, team_id: str, user_id: str) -> TeamMetadata:
        """Restore a soft-deleted team."""
        pk, sk = _team_keys(self.tenant_id, team_id)
        timestamp = get_current_timestamp()

        try:
            result = self.table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=(
                    "SET #status = :active, "
                    "#updated_at = :updated_at, "
                    "#updated_by = :updated_by, "
                    "#version = #version + :one "
                    "REMOVE #deleted_at, #deleted_by, #scheduled_purge_at, #ttl"
                ),
                ExpressionAttributeNames={
                    "#status": "status",
                    "#updated_at": "updated_at",
                    "#updated_by": "updated_by",
                    "#version": "version",
                    "#deleted_at": "deleted_at",
                    "#deleted_by": "deleted_by",
                    "#scheduled_purge_at": "scheduled_purge_at",
                    "#ttl": "ttl",
                },
                ExpressionAttributeValues={
                    ":active": "active",
                    ":updated_at": timestamp,
                    ":updated_by": user_id,
                    ":one": 1,
                },
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException as e:
            raise NotFoundError(f"Team '{team_id}' not found") from e

        for member_id in self._all_member_ids(team_id):
            self._set_team_in_user_teams(member_id, team_id, add=True)
        return TeamMetadata.model_validate(result["Attributes"])

    def list_teams(
        self,
        limit: int = 50,
        next_token: str | None = None,
        include_deleted: bool = False,
        visibility: str | None = None,
    ) -> tuple[list[TeamMetadata], str | None]:
        """List teams for the tenant via GSI1."""
        gsi1pk = f"{_tenant_pk(self.tenant_id)}#{_GSI1_TEAMS_PREFIX}"

        query_params: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": "GSI1PK = :pk",
            "ExpressionAttributeValues": {":pk": gsi1pk},
            "Limit": limit,
        }

        filter_parts: list[str] = []
        expr_names: dict[str, str] = {}

        if not include_deleted:
            filter_parts.append("#status = :active")
            expr_names["#status"] = "status"
            query_params["ExpressionAttributeValues"][":active"] = "active"

        if visibility is not None:
            filter_parts.append("#visibility = :visibility")
            expr_names["#visibility"] = "visibility"
            query_params["ExpressionAttributeValues"][":visibility"] = visibility

        if filter_parts:
            query_params["FilterExpression"] = " AND ".join(filter_parts)
        if expr_names:
            query_params["ExpressionAttributeNames"] = expr_names

        if next_token:
            try:
                query_params["ExclusiveStartKey"] = self._decode_cursor(next_token)
            except Exception:
                logger.warning("Invalid pagination cursor, ignoring")

        result = self.table.query(**query_params)
        teams = [TeamMetadata.model_validate(item) for item in result.get("Items", [])]

        new_next_token = None
        if "LastEvaluatedKey" in result:
            new_next_token = self._encode_cursor(result["LastEvaluatedKey"])

        return teams, new_next_token

    def delete_team_permanently(self, team_id: str) -> None:
        """Permanently delete a team and all its members."""
        pk, sk = _team_keys(self.tenant_id, team_id)
        self.table.delete_item(Key={"PK": pk, "SK": sk})

        members, _ = self.list_members(team_id, limit=1000)
        for member in members:
            self.remove_member(team_id, member.user_id)

    def erase_tenant_teams(self) -> dict[str, int]:
        """Erase every team (+ members + per-team admin grants) for this tenant.

        AC #3 — the teams-domain handler for the Story-4.7
        ``TenantDeletionRequested`` cascade. Lists ALL teams for
        the repo's tenant (including soft-deleted) via GSI1 and permanently
        deletes each — the team METADATA row, every ``MEMBER#`` row, and any
        per-team admin-grant rows under the team's partition. Idempotent.

        Returns ``{"teams_deleted": int, "members_deleted": int}``.
        """
        teams_deleted = 0
        members_deleted = 0

        next_token: str | None = None
        while True:
            teams, next_token = self.list_teams(
                limit=100, next_token=next_token, include_deleted=True
            )
            for team in teams:
                # Count + remove members first, then the team metadata + any
                # remaining rows under the team partition (admin grants, etc.).
                members, _ = self.list_members(team.team_id, limit=1000)
                members_deleted += len(members)
                self._delete_team_partition(team.team_id)
                teams_deleted += 1
            if not next_token:
                break

        # The member's-teams projection rows are emptied above; delete them.
        last_key = None
        while True:
            params: dict[str, Any] = {
                "IndexName": "GSI1",
                "KeyConditionExpression": "GSI1PK = :pk",
                "ExpressionAttributeValues": {
                    ":pk": f"{_tenant_pk(self.tenant_id)}#{_GSI1_USER_TEAMS}"
                },
            }
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self.table.query(**params)
            for item in response.get("Items", []):
                self.table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break

        return {"teams_deleted": teams_deleted, "members_deleted": members_deleted}

    def _delete_team_partition(self, team_id: str) -> None:
        """Delete every item under a team's partition (metadata + members + grants)."""
        pk = _team_pk(self.tenant_id, team_id)
        last_key = None
        while True:
            params: dict[str, Any] = {
                "KeyConditionExpression": "PK = :pk",
                "ExpressionAttributeValues": {":pk": pk},
            }
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self.table.query(**params)
            for item in response.get("Items", []):
                sk = item["SK"]
                if sk.startswith(_MEMBER_PREFIX):
                    self._set_team_in_user_teams(sk[len(_MEMBER_PREFIX) :], team_id, add=False)
                self.table.delete_item(Key={"PK": item["PK"], "SK": sk})
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break

    # ------------------------------------------------------------------
    # Per-team administration (ABAC grant, no team-role enum)
    # ------------------------------------------------------------------

    def add_team_admin(self, team_id: str, user_id: str, granted_by: str) -> None:
        """Grant per-team admin authority to a user (ABAC grant on the team).

        Stored ``PK=TENANT#{t}#TEAM#{id}``, ``SK=ADMIN#{userId}`` — a per-team
        relationship, NOT a role enum. Scoped to this team only, so it never
        confers authority over another team. Erased with the
        team partition on tenant/team deletion. Idempotent.
        """
        self.table.put_item(
            Item={
                "PK": _team_pk(self.tenant_id, team_id),
                "SK": f"{_ADMIN_PREFIX}{user_id}",
                "entity_type": "TEAM_ADMIN",
                "tenant_id": self.tenant_id,
                "team_id": team_id,
                "user_id": user_id,
                "granted_by": granted_by,
                "granted_at": get_current_timestamp(),
            }
        )

    def remove_team_admin(self, team_id: str, user_id: str) -> None:
        """Revoke a per-team admin grant. Idempotent."""
        self.table.delete_item(
            Key={"PK": _team_pk(self.tenant_id, team_id), "SK": f"{_ADMIN_PREFIX}{user_id}"}
        )

    def is_team_admin(self, team_id: str, user_id: str) -> bool:
        """True iff the user holds a per-team admin grant for THIS team (AC #2)."""
        response = self.table.get_item(
            Key={"PK": _team_pk(self.tenant_id, team_id), "SK": f"{_ADMIN_PREFIX}{user_id}"}
        )
        return "Item" in response

    def list_team_admins(self, team_id: str) -> list[str]:
        """List the user ids with a per-team admin grant for the team."""
        from boto3.dynamodb.conditions import Key

        response = self.table.query(
            KeyConditionExpression=Key("PK").eq(_team_pk(self.tenant_id, team_id))
            & Key("SK").begins_with(_ADMIN_PREFIX),
        )
        return [item["user_id"] for item in response.get("Items", []) if "user_id" in item]

    def add_member(
        self,
        team_id: str,
        user_id: str,
        added_by: str,
        *,
        email: str = "",
        given_name: str = "",
        family_name: str = "",
    ) -> TeamMember:
        """Add a member to a team."""
        pk, sk = _team_member_keys(self.tenant_id, team_id, user_id)
        timestamp = get_current_timestamp()

        member = TeamMember(
            tenant_id=self.tenant_id,
            team_id=team_id,
            user_id=user_id,
            email=email,
            given_name=given_name,
            family_name=family_name,
            added_at=timestamp,
            added_by=added_by,
        )

        item = {
            "PK": pk,
            "SK": sk,
            "GSI1PK": f"{_tenant_pk(self.tenant_id)}#{_USER_PREFIX}{user_id}",
            "GSI1SK": f"{_TEAM_PREFIX}{team_id}",
            **member.model_dump(mode="json"),
        }
        team_pk, team_sk = _team_keys(self.tenant_id, team_id)

        # Member row + counter in ONE transaction. The row is written only
        # if absent, so a retried or duplicate add can no longer bump the counter
        # again, and a crash can no longer leave a row without its +1 (or, when the
        # counter write failed, a row nothing ever removed).
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self.table_name,
                            "Key": {"PK": team_pk, "SK": team_sk},
                            "UpdateExpression": (
                                "SET #member_count = if_not_exists(#member_count, :zero) + :one"
                            ),
                            "ExpressionAttributeNames": {"#member_count": "member_count"},
                            "ExpressionAttributeValues": {":one": 1, ":zero": 0},
                        }
                    },
                    self._user_teams_update(user_id, team_id, add=True),
                ]
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            reasons = exc.response.get("CancellationReasons", [])
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                # Already a member: idempotent success, counter untouched.
                existing = self.get_member(team_id, user_id)
                if existing is not None:
                    return existing
            raise

        return member

    def remove_member(self, team_id: str, user_id: str) -> None:
        """Remove a member from a team.

        Idempotent: only decrements ``member_count`` when a member row actually
        existed (the delete is conditional on ``attribute_exists``). A double
        remove — or removing a user who was never a real member row — is a no-op
        and never drives the counter below 0. The decrement is additionally
        floored at 0 so a pre-existing drift can't underflow.
        """
        pk, sk = _team_member_keys(self.tenant_id, team_id, user_id)
        team_pk, team_sk = _team_keys(self.tenant_id, team_id)
        delete = {
            "Delete": {
                "TableName": self.table_name,
                "Key": {"PK": pk, "SK": sk},
                "ConditionExpression": "attribute_exists(PK)",
            }
        }
        # Floor-guard: only decrement while the count is > 0, so it can never go
        # negative even if the stored counter had drifted.
        decrement = {
            "Update": {
                "TableName": self.table_name,
                "Key": {"PK": team_pk, "SK": team_sk},
                "UpdateExpression": "SET #member_count = #member_count - :one",
                "ConditionExpression": "#member_count > :zero",
                "ExpressionAttributeNames": {"#member_count": "member_count"},
                "ExpressionAttributeValues": {":one": 1, ":zero": 0},
            }
        }
        # Delete + decrement in ONE transaction: a crash between the two
        # can no longer leave the counter one too high.
        try:
            self._client.transact_write_items(
                TransactItems=[
                    delete,
                    decrement,
                    self._user_teams_update(user_id, team_id, add=False),
                ]
            )
            return
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            reasons = exc.response.get("CancellationReasons", [])
            codes = [r.get("Code") for r in reasons]
            cancelled = exc
        if codes and codes[0] == "ConditionalCheckFailed":
            # No such member row — nothing to remove, don't touch the counter.
            return
        if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
            # The row exists but the counter is already at 0 (pre-existing drift):
            # remove the row on its own and leave the counter where it is.
            with contextlib.suppress(
                self.table.meta.client.exceptions.ConditionalCheckFailedException
            ):
                self.table.delete_item(
                    Key={"PK": pk, "SK": sk}, ConditionExpression="attribute_exists(PK)"
                )
            self._set_team_in_user_teams(user_id, team_id, add=False)
            return
        raise cancelled

    def get_member(self, team_id: str, user_id: str) -> TeamMember | None:
        """Get a member record."""
        pk, sk = _team_member_keys(self.tenant_id, team_id, user_id)
        result = self.table.get_item(Key={"PK": pk, "SK": sk})
        item = result.get("Item")
        if not item:
            return None
        return TeamMember.model_validate(item)

    def list_members(
        self,
        team_id: str,
        limit: int = 50,
        next_token: str | None = None,
    ) -> tuple[list[TeamMember], str | None]:
        """List members of a team."""
        pk = _team_pk(self.tenant_id, team_id)

        query_params: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :member_prefix)",
            "ExpressionAttributeValues": {
                ":pk": pk,
                ":member_prefix": _MEMBER_PREFIX,
            },
            "Limit": limit,
        }

        if next_token:
            try:
                query_params["ExclusiveStartKey"] = self._decode_cursor(next_token)
            except Exception:
                logger.warning("Invalid pagination cursor, ignoring")

        result = self.table.query(**query_params)
        members = [TeamMember.model_validate(item) for item in result.get("Items", [])]

        new_next_token = None
        if "LastEvaluatedKey" in result:
            new_next_token = self._encode_cursor(result["LastEvaluatedKey"])

        return members, new_next_token

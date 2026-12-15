"""Users deprovision worker — the subscriber to the tenant-deletion
cascade-erasure contract (``media-lake.tenants`` / ``TenantDeletionRequested``).

When a tenant cascade delete is approved, the tenants domain erases its own
partition and publishes ``TenantDeletionRequested``. This EventBridge-triggered
worker erases the USERS domain's tenant-scoped data:

  1. delete every ``TENANT#{tenant_id}#USER#*`` partition (profile, settings,
     favorites, history, saved searches, recent assets), including those of
     members removed earlier, then every ``MEMBERSHIP#TENANT#{tenant_id}`` row;
  2. clear any ACTIVE_TENANT pointer aimed at the deleted tenant;
  3. for any principal with NO membership in another tenant (orphaned), clean
     up their external identity (Cognito ``admin_delete_user``) — done FIRST;
  4. publish ``TenantDataErased`` (domain=users) so the 8.5 verification can
     confirm completion against the contract version.

Cross-domain is EventBridge-only (no Lambda-to-Lambda). Steps 3 then 1-2 run in
that order so a failed identity delete is retried with the members still
discoverable. Delivery failures go to the rule's DLQ and function errors, after
Lambda's async retries, to the same queue as an on-failure destination. The
``default`` tenant is never erased.
"""

import os
import re
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import TenantDataErased, UserDeleted

from shared_utilities import background_middleware, tenant_erasure
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

USERS_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
COGNITO_USER_POOL_ID = os.environ.get("COGNITO_USER_POOL_ID", "")

# The default tenant is never deleted (tenant-deletion guard) — refuse to erase it
# even if a malformed event arrives, so the carve-out/bootstrap can't regress.
DEFAULT_TENANT_ID = "default"

_member_repo: Any = None
_cognito: Any = None


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """EventBridge handler: erase the users domain's data for a deleted tenant."""
    detail = event.get("detail", {})
    tenant_id = detail.get("tenant_id", "")
    contract_version = str(detail.get("erasure_contract_version", "1"))

    if not tenant_id:
        logger.warning("Missing tenant_id in TenantDeletionRequested — nothing to erase")
        metrics.add_metric(name="TenantErasureSkipped", unit=MetricUnit.Count, value=1)
        return

    if tenant_id == DEFAULT_TENANT_ID:
        # Defensive: the default tenant cannot be deleted; never erase it.
        logger.error(
            "Refusing to erase the default tenant's users data", extra={"tenant_id": tenant_id}
        )
        metrics.add_metric(name="TenantErasureRefusedDefault", unit=MetricUnit.Count, value=1)
        return

    repo = _repo()
    if repo is None:
        # Fail loud (re-raise) so the EventBridge retry + DLQ engage — silently
        # skipping would leave a deleted tenant's memberships stranded.
        raise RuntimeError("USERS_TABLE_NAME not configured — cannot erase tenant data")

    # Identities first, memberships second. Deleting the membership rows takes
    # the users out of the tenant's member index, so if an identity delete then
    # failed, a retry could no longer find that user and the identity leaked.
    orphaned = repo.find_tenant_orphans(tenant_id)
    principals_erased = _cleanup_orphaned_identities(orphaned)
    _announce_erased_identities(orphaned, tenant_id)
    # Every TENANT#{t}#USER#* partition (profile, settings, favorites, history,
    # saved searches, recent assets). Found by key prefix, not the member index:
    # a member removed before the tenant was deleted is no longer in the index,
    # but their per-tenant data is still there.
    user_records_deleted = _erase_tenant_user_records(repo._table, tenant_id)
    memberships_deleted = repo.erase_tenant_memberships(tenant_id)

    logger.info(
        "Erased users-domain data for deleted tenant",
        extra={
            "tenant_id": tenant_id,
            "memberships_deleted": memberships_deleted,
            "orphaned_principals": len(orphaned),
            "principals_erased": principals_erased,
            "user_records_deleted": user_records_deleted,
        },
    )
    metrics.add_metric(
        name="TenantMembershipsErased", unit=MetricUnit.Count, value=memberships_deleted
    )
    metrics.add_metric(
        name="OrphanedPrincipalsErased", unit=MetricUnit.Count, value=principals_erased
    )

    # Ack completion for the 8.5 verification.
    tenant_erasure.publish_ack(
        TenantDataErased(
            tenant_id=tenant_id,
            memberships_deleted=memberships_deleted,
            principals_erased=principals_erased,
            erasure_contract_version=contract_version,
        ),
        publish=publish_event,
    )


def _erase_tenant_user_records(table: Any, tenant_id: str) -> int:
    """Delete every ``TENANT#{tenant_id}#USER#*`` item: all users' per-tenant data.

    A Scan, because the partitions cannot be enumerated from memberships alone: a
    user removed from the tenant earlier keeps their partition while their
    membership row is gone. Scoped to the one tenant by the partition-key prefix
    (``TENANT#{t}#USER#`` cannot match another tenant: the id is followed by ``#``).
    Runs here, on the asynchronous erasure path, never on a request. A failure
    propagates so the target's retry and DLQ engage.
    """
    from boto3.dynamodb.conditions import Attr

    prefix = f"TENANT#{tenant_id}#USER#"
    deleted = 0
    params: dict[str, Any] = {
        "FilterExpression": Attr("PK").begins_with(prefix),
        "ProjectionExpression": "PK, SK",
    }
    while True:
        response = table.scan(**params)
        items = response.get("Items", [])
        if items:
            with table.batch_writer() as batch:
                for item in items:
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            deleted += len(items)
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return deleted
        params["ExclusiveStartKey"] = last_key


def _cleanup_orphaned_identities(user_ids: list[str]) -> int:
    """Delete the external (Cognito) identity of principals with no other tenant.

    A user who was only ever a member of the deleted tenant is fully removed
    (complete erasure). Local users have their ``sub`` as the username,
    but a federated (SSO) user's username is ``{Provider}_{id}``, so when the
    delete by sub finds nobody the username is looked up by sub and deleted.
    Treating that miss as "already gone" left every SSO identity behind.
    Returns how many identities this call deleted; one that was already gone is
    not counted.

    Every user is attempted, then the call raises if any delete failed. The
    raise fails the invocation before memberships are erased or the
    ``TenantDataErased`` ack is published, so Lambda's async retries and the
    failure destination take over. A retry is safe: deleted identities come
    back as ``UserNotFoundException``.
    """
    if not user_ids:
        return 0
    if not COGNITO_USER_POOL_ID:
        raise RuntimeError("COGNITO_USER_POOL_ID not configured — cannot erase orphaned identities")

    client = _cognito_client()
    erased = 0
    failed: list[str] = []
    for user_id in user_ids:
        try:
            try:
                client.admin_delete_user(UserPoolId=COGNITO_USER_POOL_ID, Username=user_id)
            except client.exceptions.UserNotFoundException:
                username = _federated_username(client, user_id)
                if username is None:
                    continue  # already gone
                client.admin_delete_user(UserPoolId=COGNITO_USER_POOL_ID, Username=username)
            erased += 1
        except client.exceptions.UserNotFoundException:
            continue
        except ClientError as e:
            failed.append(user_id)
            logger.warning(
                "Failed to delete orphaned Cognito identity",
                extra={"user_id": user_id, "error_code": e.response.get("Error", {}).get("Code")},
            )
    if failed:
        raise RuntimeError(f"{len(failed)} orphaned identities could not be deleted; will retry")
    return erased


def _announce_erased_identities(user_ids: list[str], tenant_id: str) -> None:
    """Publish ``UserDeleted`` for every orphan whose identity is now gone.

    Other domains hold data about the person, not only the tenant: the Me service
    keeps their own settings, which a tenant erasure does not reach. Published for
    every orphan, including those whose identity was already gone on a retry, since
    the subscribers' erasure is idempotent.
    """
    for user_id in user_ids:
        publish_event(
            UserDeleted(
                user_id=user_id,
                tenant_id=tenant_id,
                deleted_by="tenant-deletion",
                identity_deleted=True,
            )
        )


def _repo() -> Any:
    global _member_repo
    if _member_repo is None and USERS_TABLE_NAME:
        # Own-domain repo (membership rows live on the users table). Keeps the
        # worker's Lambda bundle self-contained — no cross-domain import.
        from infra.repositories import UserRepository

        _member_repo = UserRepository(table_name=USERS_TABLE_NAME)
    return _member_repo


_SUB_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _federated_username(client: Any, sub: str) -> str | None:
    """The username of the (federated) user whose ``sub`` is ``sub``, if any.

    A non-UUID never reaches the ListUsers filter, which has no escape. Errors
    propagate: an unknown answer must fail the delete, not skip it.
    """
    if not _SUB_RE.match(sub or ""):
        return None
    result = client.list_users(UserPoolId=COGNITO_USER_POOL_ID, Filter=f'sub = "{sub}"', Limit=1)
    users = result.get("Users", [])
    return users[0].get("Username") if users else None


def _cognito_client() -> Any:
    global _cognito
    if _cognito is None:
        _cognito = boto3.client("cognito-idp")
    return _cognito

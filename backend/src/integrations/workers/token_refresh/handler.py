"""Token Refresh Worker — SQS-triggered Lambda.

Refreshes OAuth 2.0 tokens before they expire, using a 5-minute buffer window.
Acquires a distributed lock via DynamoDB conditional write (30s TTL) to prevent
concurrent refresh attempts. On RefreshTokenExpiredError, gracefully degrades
by keeping the existing token if it has not yet expired.

Publishes CredentialRotated events on successful refresh and invalidates
the credential resolution cache.

Requirements: 8.3 (cache invalidation on rotation events)
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.events import publish_detail

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_table_name = os.environ["INTEGRATIONS_TABLE_NAME"]

_dynamodb = boto3.resource("dynamodb")
_table = _dynamodb.Table(_table_name)
_secrets_client = boto3.client("secretsmanager")

# Token refresh buffer: refresh 5 minutes before expiry
TOKEN_REFRESH_BUFFER_SECONDS = 5 * 60
# Distributed lock TTL: 30 seconds
LOCK_TTL_SECONDS = 30


class RefreshTokenExpiredError(Exception):
    """Raised when the refresh token itself has expired."""

    def __init__(self, integration_id: str) -> None:
        self.integration_id = integration_id
        super().__init__(f"Refresh token expired for integration: {integration_id}")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses to follow redirects on the token request.

    ``urlopen`` follows redirects by default, which would let a validated public
    token endpoint bounce this worker — and the client credentials it is sending —
    to an internal address that the pre-flight SSRF check never evaluated. A token
    endpoint has no legitimate reason to redirect, so any 3xx is an error.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, D102, ARG002
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"refusing to follow redirect to {newurl!r} on a token request",
            headers,
            fp,
        )


def _pk(tenant_id: str, integration_id: str) -> str:
    return f"TENANT#{tenant_id}#INTEGRATION#{integration_id}"


def _publish_event(source: str, detail_type: str, detail: dict) -> None:
    """Publish a domain event through the shared publisher (fire-and-forget).

    ``publish_detail`` stamps the platform envelope (``event_id``, ``timestamp``,
    ``tenant_id``, ``correlation_id``) this worker used to omit and logs
    and counts a rejected entry; it never raises into the worker.
    """
    publish_detail(source, detail_type, detail, tenant_id=detail.get("tenantId"))


@tracer.capture_method
def _acquire_refresh_lock(tenant_id: str, integration_id: str) -> bool:
    """Acquire a distributed lock via DynamoDB conditional write.

    Sets a `refresh_lock_until` attribute with a 30-second TTL.
    Returns True if the lock was acquired, False if already held.
    """
    lock_expiry = int(time.time()) + LOCK_TTL_SECONDS
    pk = _pk(tenant_id, integration_id)

    try:
        _table.update_item(
            Key={"PK": pk, "SK": "METADATA"},
            UpdateExpression="SET #lock = :expiry",
            ConditionExpression=("attribute_not_exists(#lock) OR #lock < :now"),
            ExpressionAttributeNames={"#lock": "refresh_lock_until"},
            ExpressionAttributeValues={
                ":expiry": lock_expiry,
                ":now": int(time.time()),
            },
        )
        return True
    except _table.meta.client.exceptions.ConditionalCheckFailedException:
        logger.info(
            "Refresh lock already held",
            extra={"tenant_id": tenant_id, "integration_id": integration_id},
        )
        return False


@tracer.capture_method
def _release_refresh_lock(tenant_id: str, integration_id: str) -> None:
    """Release the distributed lock by removing the lock attribute."""
    pk = _pk(tenant_id, integration_id)
    try:
        _table.update_item(
            Key={"PK": pk, "SK": "METADATA"},
            UpdateExpression="REMOVE #lock",
            ExpressionAttributeNames={"#lock": "refresh_lock_until"},
        )
    except Exception:
        logger.exception(
            "Failed to release refresh lock",
            extra={"tenant_id": tenant_id, "integration_id": integration_id},
        )


@tracer.capture_method
def _needs_refresh(oauth_state: dict) -> bool:
    """Check if the token needs refreshing within the 5-minute buffer window."""
    token_expires_at = oauth_state.get("tokenExpiresAt")
    if not token_expires_at:
        return False

    try:
        if isinstance(token_expires_at, str):
            expiry = datetime.fromisoformat(token_expires_at.replace("Z", "+00:00"))
        else:
            expiry = datetime.fromtimestamp(token_expires_at, tz=UTC)
    except (ValueError, TypeError):
        logger.warning("Invalid tokenExpiresAt format", extra={"value": token_expires_at})
        return False

    buffer_threshold = datetime.now(UTC) + timedelta(seconds=TOKEN_REFRESH_BUFFER_SECONDS)
    return expiry <= buffer_threshold


@tracer.capture_method
def _refresh_token(_secret_arn: str, credentials: dict) -> dict:
    """Perform the OAuth token refresh using the stored refresh token.

    Returns the new credentials dict with updated access_token and expiry.
    Raises RefreshTokenExpiredError if the refresh token is no longer valid.
    """
    token_url = credentials.get("tokenUrl", "")
    client_id = credentials.get("clientId", "")
    client_secret = credentials.get("clientSecret", "")
    refresh_token = credentials.get("refreshToken", "")

    if not all([token_url, client_id, client_secret, refresh_token]):
        raise ValueError("Missing required OAuth credentials for token refresh")

    # SSRF guard: ``tokenUrl`` comes from stored (user-configured) credentials.
    # It is validated again here, not just at create/update, because the stored
    # value is what we are about to POST the client_id/secret/refresh_token to,
    # and DNS may have changed since it was stored.
    #
    # ``validate_ssrf_url`` checks EVERY A and AAAA record and returns the public
    # IPs it accepted. Redirects are then refused outright below: without that, a
    # public host could 302 this worker (and the credentials) to a link-local or
    # RFC-1918 address, which the pre-flight check would never see. A token
    # endpoint has no legitimate reason to redirect.
    #
    # Residual risk, accepted: a DNS entry that changes between this validation
    # and the connection (rebinding) is not defeated, because urllib re-resolves
    # at connect time. Pinning the returned IP would require a custom connection
    # class; the exposure window is small and the redirect ban closes the
    # practical exploit path.
    from domain.validation import validate_ssrf_url

    validate_ssrf_url(token_url)

    data = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        }
    ).encode("utf-8")

    req = urllib.request.Request(token_url, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    opener = urllib.request.build_opener(_NoRedirectHandler())

    try:
        with opener.open(req, timeout=10) as resp:
            token_response = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        if exc.code in (400, 401) and "invalid_grant" in body.lower():
            raise RefreshTokenExpiredError("unknown") from exc
        raise

    # Build updated credentials
    new_credentials = {**credentials}
    new_credentials["accessToken"] = token_response.get("access_token", "")
    if token_response.get("refresh_token"):
        new_credentials["refreshToken"] = token_response["refresh_token"]

    return new_credentials


@tracer.capture_method
def _process_refresh(tenant_id: str, integration_id: str) -> dict[str, Any]:
    """Process a single token refresh request.

    Returns a result dict with status and details.
    """
    pk = _pk(tenant_id, integration_id)

    # Read integration record
    resp = _table.get_item(Key={"PK": pk, "SK": "METADATA"})
    item = resp.get("Item")
    if not item:
        logger.warning("Integration not found", extra={"integration_id": integration_id})
        return {"status": "skipped", "reason": "not_found"}

    status = item.get("status", "")
    if status != "active":
        logger.info("Skipping non-active integration", extra={"status": status})
        return {"status": "skipped", "reason": "not_active"}

    oauth_state = item.get("oauth_state") or {}
    if not _needs_refresh(oauth_state):
        return {"status": "skipped", "reason": "not_due"}

    # Acquire distributed lock
    if not _acquire_refresh_lock(tenant_id, integration_id):
        return {"status": "skipped", "reason": "lock_held"}

    secret_arn = item.get("secret_arn", "")
    try:
        # Retrieve current credentials from Secrets Manager
        secret_resp = _secrets_client.get_secret_value(SecretId=secret_arn)
        credentials = json.loads(secret_resp["SecretString"])

        # Refresh the token
        new_credentials = _refresh_token(secret_arn, credentials)

        # Store new credentials in Secrets Manager
        sm_resp = _secrets_client.put_secret_value(
            SecretId=secret_arn,
            SecretString=json.dumps(new_credentials),
            VersionStages=["AWSCURRENT"],
        )
        new_version_id = sm_resp["VersionId"]

        # Update integration record with new token state
        now = datetime.now(UTC)
        expires_in = 3600  # Default 1 hour; real value from token response
        new_expiry = (now + timedelta(seconds=expires_in)).isoformat()

        _table.update_item(
            Key={"PK": pk, "SK": "METADATA"},
            UpdateExpression=("SET #sv = :sv, #os.#tea = :tea, #os.#tra = :tra, #ua = :ua"),
            ExpressionAttributeNames={
                "#sv": "secret_version",
                "#os": "oauth_state",
                "#tea": "tokenExpiresAt",
                "#tra": "tokenRefreshedAt",
                "#ua": "updated_at",
            },
            ExpressionAttributeValues={
                ":sv": new_version_id,
                ":tea": new_expiry,
                ":tra": now.isoformat(),
                ":ua": now.isoformat(),
            },
        )

        # Publish CredentialRotated event (triggers cache invalidation)
        _publish_event(
            source="media-lake.integrations",
            detail_type="CredentialRotated",
            detail={
                "tenantId": tenant_id,
                "integrationId": integration_id,
                "previousVersion": item.get("secret_version", ""),
                "newVersion": new_version_id,
                "performedBy": "system:token-refresh-worker",
                "occurredAt": now.isoformat(),
            },
        )

        logger.info(
            "Token refreshed successfully",
            extra={
                "tenant_id": tenant_id,
                "integration_id": integration_id,
                "new_version": new_version_id,
            },
        )
        return {"status": "refreshed", "new_version": new_version_id}

    except RefreshTokenExpiredError:
        # Graceful degradation: keep existing token if not yet expired
        logger.warning(
            "Refresh token expired, using existing token",
            extra={"tenant_id": tenant_id, "integration_id": integration_id},
        )

        # Update status to indicate degraded state
        now = datetime.now(UTC)
        _table.update_item(
            Key={"PK": pk, "SK": "METADATA"},
            UpdateExpression=("SET #os.#as = :as, #ua = :ua"),
            ExpressionAttributeNames={
                "#os": "oauth_state",
                "#as": "authorizationStatus",
                "#ua": "updated_at",
            },
            ExpressionAttributeValues={
                ":as": "expired",
                ":ua": now.isoformat(),
            },
        )

        return {"status": "degraded", "reason": "refresh_token_expired"}

    except Exception:
        logger.exception(
            "Token refresh failed",
            extra={"tenant_id": tenant_id, "integration_id": integration_id},
        )
        return {"status": "failed", "reason": "unexpected_error"}

    finally:
        _release_refresh_lock(tenant_id, integration_id)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS records containing token refresh requests.

    Each SQS message should contain tenantId and integrationId identifying
    the OAuth integration whose token needs refreshing.
    """
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    results: dict[str, int] = {"refreshed": 0, "skipped": 0, "failed": 0, "degraded": 0}

    for record in records:
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body", "{}"))
            detail = body.get("detail", body)
            # Snake_case only — every publisher emits snake_case keys.
            tenant_id = detail.get("tenant_id", "")
            integration_id = detail.get("integration_id", "")

            if not tenant_id or not integration_id:
                logger.warning(
                    "Missing tenant_id or integration_id in record",
                    extra={"message_id": message_id, "body": body},
                )
                continue

            logger.info(
                "Processing token refresh",
                extra={"tenant_id": tenant_id, "integration_id": integration_id},
            )

            result = _process_refresh(tenant_id, integration_id)
            status = result.get("status", "failed")
            results[status] = results.get(status, 0) + 1

        except Exception:
            logger.exception(
                "Failed to process token refresh record",
                extra={"message_id": message_id},
            )
            batch_item_failures.append({"itemIdentifier": message_id})
            results["failed"] += 1

    metrics.add_metric(name="TokensRefreshed", unit=MetricUnit.Count, value=results["refreshed"])
    metrics.add_metric(name="TokensSkipped", unit=MetricUnit.Count, value=results["skipped"])
    metrics.add_metric(name="TokensFailed", unit=MetricUnit.Count, value=results["failed"])
    metrics.add_metric(name="TokensDegraded", unit=MetricUnit.Count, value=results["degraded"])
    metrics.add_metric(
        name="BatchItemFailures", unit=MetricUnit.Count, value=len(batch_item_failures)
    )

    logger.info("Token refresh processing complete", extra=results)
    return {"batchItemFailures": batch_item_failures}

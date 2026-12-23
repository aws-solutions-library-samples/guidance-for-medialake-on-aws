"""Agent Fabric — teams AWS_IAM read client.

The agents service asks the teams domain three questions through its
service-only AWS_IAM routes, never through the teams table:

* ``POST /teams/keep-existing`` with ``{tenantId, teamIds}`` — which teams exist?
* ``GET  /teams/{teamId}/member-ids?tenantId&pageSize&cursor`` — a team's members.
* ``GET  /teams/{teamId}/admin-check?tenantId&userId`` — is this user a team admin?

Each request is SigV4-signed (``execute-api``) with ``X-Source-Service`` and
``X-Tenant-ID`` inside the signature, and sent through the shared
``HttpClient``. The base URL is ``PLATFORM_API_BASE_URL``.

Failure handling: an admin check or a
keep-existing call that fails raises ``TeamsUnavailable`` (503 with
Retry-After, never an allow); a member lookup that fails returns what it has,
because it must never block a pause.
"""

from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import FabricError, SharedErrorCode

#: The teams API base URL (the shared REST API stage).
_PLATFORM_API_BASE_URL_ENV = "PLATFORM_API_BASE_URL"

#: Names this caller to the authorizer's IAM strategy (it fails closed when the
#: header is absent). Every internal SigV4 client sets its own source service.
_SOURCE_SERVICE = "agents-api"

#: The interrupt fan-out notifies at most this many team members.
_MEMBER_CAP = 50

#: How long a caller should wait before retrying.
RETRY_AFTER_SECONDS = 5

_logger = Logger(child=True)


class TeamsUnavailable(FabricError):
    """503 with Retry-After: a team lookup failed, so nothing is allowed."""

    def __init__(self, message: str = "the teams service is unavailable") -> None:
        super().__init__(
            SharedErrorCode.SERVICE_UNAVAILABLE,
            message,
            http_status=503,
            details={"retryAfterSeconds": RETRY_AFTER_SECONDS},
        )


class TeamsClient:
    """teams read client over the three service routes."""

    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = (base_url or os.environ.get(_PLATFORM_API_BASE_URL_ENV, "")).strip()

    # -- the three lookups ----------------------------------------------------

    def keep_tenant_teams(self, *, tenant_id: str, teams: list[str]) -> list[str]:
        """Keep a snapshot's teams to those that exist in this tenant.

        One keep-existing call (every team is a tenant Teams row; there are no
        system teams). Order is preserved and duplicates dropped.
        """
        if not tenant_id:
            raise ValueError("tenant_id is required")
        ordered = list(dict.fromkeys(teams))
        custom = ordered
        existing: set[str] = set()
        if custom:
            body = self._call(
                "POST",
                "/teams/keep-existing",
                tenant_id=tenant_id,
                json_body={"tenantId": tenant_id, "teamIds": custom},
            )
            existing = {
                str(t.get("teamId"))
                for t in (body.get("data") or {}).get("teams") or []
                if isinstance(t, dict)
            }
        return [t for t in ordered if t in existing]

    def is_team_admin(self, team_id: str, user_id: str, *, tenant_id: str) -> bool:
        """Whether *user_id* is an admin of *team_id*, as the Teams service answers.

        An authorization decision (team skills and team MCP servers), so it fails
        closed: a refused, failed or malformed answer raises TeamsUnavailable (503
        with Retry-After), never an allow. A blank id is simply not an admin.
        """
        if not (tenant_id and team_id and user_id):
            return False
        body = self._call(
            "GET",
            f"/teams/{urllib.parse.quote(team_id, safe='')}/admin-check",
            tenant_id=tenant_id,
            params={"tenantId": tenant_id, "userId": user_id},
        )
        data = body.get("data") if isinstance(body, dict) else None
        answer = data.get("isAdmin") if isinstance(data, dict) else None
        if not isinstance(answer, bool):
            _logger.warning("teams admin-check answered no boolean", extra={"team_id": team_id})
            raise TeamsUnavailable("the team-admin check gave no answer")
        return answer

    def members(self, team_id: str, *, tenant_id: str) -> list[str]:
        """A team's member ids, paged, up to 50; best-effort."""
        if not tenant_id or not self._base_url:
            _logger.warning("teams members lookup has no tenant or base URL; returning empty")
            return []
        members: list[str] = []
        cursor: str | None = None
        try:
            while len(members) < _MEMBER_CAP:
                params = {"tenantId": tenant_id, "pageSize": str(_MEMBER_CAP)}
                if cursor:
                    params["cursor"] = cursor
                body = self._call(
                    "GET",
                    f"/teams/{urllib.parse.quote(team_id, safe='')}/member-ids",
                    tenant_id=tenant_id,
                    params=params,
                )
                data = body.get("data") or {}
                members.extend(str(m) for m in data.get("items") or [] if m)
                cursor = (data.get("pagination") or {}).get("nextCursor")
                if not cursor:
                    break
        except TeamsUnavailable as exc:
            _logger.warning(
                "teams members lookup failed; returning what we have",
                extra={"team_id": team_id, "error": str(exc)},
            )
        return members[:_MEMBER_CAP]

    # -- transport ------------------------------------------------------------

    def _call(
        self,
        method: str,
        path: str,
        *,
        tenant_id: str,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One signed call; any failure or non-2xx raises TeamsUnavailable."""
        if not self._base_url:
            raise TeamsUnavailable("the teams base URL is not configured")
        from shared_utilities.http_client import HttpClient, HttpClientConfig, RetryPolicy

        base = self._base_url.rstrip("/")
        client = HttpClient(
            config=HttpClientConfig(
                service_name="teams-lookups",
                base_url=base,
                retry_policy=RetryPolicy.background(),
            )
        )
        try:
            data = json.dumps(json_body, separators=(",", ":")) if json_body is not None else None
            headers = _sign(method, f"{base}{path}", params, data, tenant_id)
            if method == "GET":
                response = client.get(path, params=params, headers=headers)
            else:
                # The signed bytes are sent as they are, so the signature holds.
                response = client.post(path, data=data, headers=headers)
            if not response.ok:
                _logger.warning(
                    "teams lookup refused", extra={"status": response.status_code, "path": path}
                )
                raise TeamsUnavailable(f"teams lookup answered {response.status_code}")
            return response.json() or {}
        except TeamsUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 — a failed lookup never allows
            _logger.warning(
                "teams lookup failed", extra={"path": path, "error": type(exc).__name__}
            )
            raise TeamsUnavailable("teams lookup failed") from exc
        finally:
            client.close()


def _sign(
    method: str,
    url: str,
    params: dict[str, str] | None,
    data: str | None,
    tenant_id: str,
) -> dict[str, str]:
    """SigV4-sign (``execute-api``) a request and return the headers to send.

    The query string is folded into the signed URL; ``data`` is the exact body
    the caller sends.
    """
    import botocore.session
    from botocore.awsrequest import AWSRequest

    from shared_utilities.service_signing import sign_platform_request

    region = os.environ.get("AWS_REGION", "us-east-1")
    signed_url = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    headers = {
        # The authorizer's IAM strategy resolves this caller and its tenant from
        # these two signed headers; both must be inside the SigV4 set.
        "X-Source-Service": _SOURCE_SERVICE,
        "X-Tenant-ID": tenant_id,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    # The authorizer runs the proof against STS and binds agents-api to its role.
    from shared_utilities.caller_proof import proof_headers

    headers.update(proof_headers(url))
    credentials = botocore.session.Session().get_credentials()
    if credentials is None:
        raise RuntimeError("no AWS credentials available for SigV4 signing")
    request = AWSRequest(method=method, url=signed_url, headers=headers, data=data)
    # The identity proof plus SigV4: the authorizer binds the caller by its role.
    sign_platform_request(request, credentials=credentials.get_frozen_credentials(), region=region)
    return dict(request.headers)

"""The OAuth connection adapters.

- ``ConnectionRepository``: connections and attempts in the tenant's registry
  partition, an attempt also findable by its session reference and its scope
  action.
- ``TokenVault``: AgentCore Identity. A workload access token for the user
  (``GetWorkloadAccessTokenForUserId`` on the agents workload identity), then
  ``GetResourceOauth2Token`` with the USER_FEDERATION flow, the landing route
  as return URL and Media Lake's state as ``customState``; completion is
  ``CompleteResourceTokenAuth`` for the same user. An access token the start
  may answer (an already-authorized user) is dropped at once and never logged
  or stored. Any service fault is ``VaultUnavailable``.
- ``ServerProfiles``: a server's credential profile as the flow needs it.
- ``ScopeActions``: the oauth-scope action and its approval.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from domain.oauth import OAuthConnectionService, ServerCredential, VaultUnavailable
from infra.fabric_repositories import _TableAdapter, _to_item, registry_keys, strip_dynamo_keys

_REGISTRY = "oauth"


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ConnectionRepository(_TableAdapter):
    def __init__(self, table_name: str | None = None, *, tenant_id: str, table: Any = None) -> None:
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id

    def _pk(self) -> str:
        return registry_keys(self._tenant_id, _REGISTRY, "")[0]

    def _all(self, prefix: str) -> list[dict[str, Any]]:
        return self._query_sk_prefix(self._pk(), prefix)

    # connections
    def get_connection(self, connection_id: str) -> Any:
        from domain.models import OAuthConnection

        item = self._get(self._pk(), f"CONNECTION#{connection_id}")
        return OAuthConnection.model_validate(strip_dynamo_keys(item)) if item else None

    def find_connection(self, *, owner_scope: str, owner_id: str, server_id: str) -> Any:
        return next(
            (
                c
                for c in self.list_connections(owner_scope=owner_scope, owner_id=owner_id)
                if c.server_id == server_id
            ),
            None,
        )

    def list_connections(self, *, owner_scope: str, owner_id: str) -> list[Any]:
        from domain.models import OAuthConnection

        return [
            OAuthConnection.model_validate(strip_dynamo_keys(i))
            for i in self._all("CONNECTION#")
            if i.get("owner_scope") == owner_scope and i.get("owner_id") == owner_id
        ]

    def put_connection(self, connection: Any) -> None:
        item = _to_item(connection)
        item.update(
            PK=self._pk(),
            SK=f"CONNECTION#{connection.connection_id}",
            record_type="fabric_oauth_connection",
        )
        self._put(item)

    # attempts
    def get_attempt(self, attempt_id: str) -> Any:
        from domain.models import OAuthAttempt

        item = self._get(self._pk(), f"ATTEMPT#{attempt_id}")
        return OAuthAttempt.model_validate(strip_dynamo_keys(item)) if item else None

    def _find_attempt(self, field: str, value: str) -> Any:
        from domain.models import OAuthAttempt

        for item in self._all("ATTEMPT#"):
            if value and item.get(field) == value:
                return OAuthAttempt.model_validate(strip_dynamo_keys(item))
        return None

    def find_attempt_by_session(self, session_ref: str) -> Any:
        return self._find_attempt("session_binding_ref", session_ref)

    def find_attempt_by_action(self, action_id: str) -> Any:
        return self._find_attempt("approval_action_id", action_id)

    def put_attempt(self, attempt: Any) -> None:
        item = _to_item(attempt)
        item.update(
            PK=self._pk(), SK=f"ATTEMPT#{attempt.attempt_id}", record_type="fabric_oauth_attempt"
        )
        # A finished attempt expires from the table a day after its own expiry.
        try:
            at = datetime.fromisoformat(attempt.expires_at.replace("Z", "+00:00"))
            item["ttl"] = int(at.timestamp()) + 86400
        except ValueError:
            pass
        self._put(item)


class TokenVault:
    """AgentCore Identity's session binding (session_binding)."""

    def __init__(
        self, *, workload_name: str | None = None, return_url: str | None = None, client: Any = None
    ):
        self._workload = workload_name or os.environ.get("AGENTS_OAUTH_WORKLOAD_NAME", "")
        self._return_url_given = return_url
        self._client = client

    @property
    def _return_url(self) -> str:
        from infra.oauth_settings import return_url

        return self._return_url_given or return_url()

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("bedrock-agentcore")
        return self._client

    def _workload_token(self, user_id: str) -> str:
        return self.client.get_workload_access_token_for_user_id(
            workloadName=self._workload, userId=user_id
        )["workloadAccessToken"]

    def start(
        self, *, provider_name: str, scopes: list[str], user_id: str, state: str, force: bool
    ) -> dict[str, Any]:
        from botocore.exceptions import BotoCoreError, ClientError

        if not (self._workload and self._return_url):
            raise VaultUnavailable()
        try:
            answer = self.client.get_resource_oauth2_token(
                workloadIdentityToken=self._workload_token(user_id),
                resourceCredentialProviderName=provider_name,
                scopes=list(scopes),
                oauth2Flow="USER_FEDERATION",
                resourceOauth2ReturnUrl=self._return_url,
                forceAuthentication=bool(force),
                customState=state,
            )
        except (ClientError, BotoCoreError) as exc:
            raise VaultUnavailable() from exc
        answer.pop("accessToken", None)  # never read or kept
        url = answer.get("authorizationUrl")
        if not url:
            # Already authorized for these scopes: force a fresh sign-in so the
            # attempt has a link the user completes.
            if force:
                raise VaultUnavailable()
            return self.start(
                provider_name=provider_name, scopes=scopes, user_id=user_id, state=state, force=True
            )
        return {"authorizationUrl": url, "sessionUri": answer.get("sessionUri")}

    def complete(self, *, session_uri: str, user_id: str) -> dict[str, Any]:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self.client.complete_resource_token_auth(
                sessionUri=session_uri, userIdentifier={"userId": user_id}
            )
        except (ClientError, BotoCoreError) as exc:
            raise VaultUnavailable() from exc
        # The completion returns nothing about the account.
        return {"accountLabel": None}


class ServerProfiles:
    def __init__(self, table_name: str | None = None, *, tenant_id: str, table: Any = None) -> None:
        self._table_name = table_name
        self._table = table
        self._tenant_id = tenant_id

    def for_server(self, server_id: str) -> ServerCredential | None:
        from infra.fabric_repositories import McpServerRepository

        repo = McpServerRepository(self._table_name, tenant_id=self._tenant_id, table=self._table)
        server = repo.get_server(server_id)
        if server is None or not server.credential_profile_id:
            return None
        profile = repo.get_profile(server.credential_profile_id)
        if profile is None:
            return None
        return ServerCredential(
            server_id=server_id,
            credential_profile_id=profile.credential_profile_id,
            kind=profile.kind.value,
            provider=profile.provider or server.display_name,
            provider_name=profile.credential_provider_name or "",
            scopes=list(profile.scopes),
        )


class ScopeActions:
    """The oauth-scope action, decided only by the user who started it."""

    def __init__(self, table_name: str, *, tenant_id: str) -> None:
        self._table = table_name
        self._tenant_id = tenant_id

    def open_scope_action(
        self,
        *,
        user_id: str,
        run_id: str | None,
        connection_id: str,
        scopes: list[str],
        expires_at: str,
    ) -> str:
        from domain.actions import ActionService
        from domain.models import EffectClass
        from infra.fabric_repositories import ActionRepository

        class _Clock:
            def now_iso(self) -> str:
                return _now()

        repo = ActionRepository(self._table)
        service = ActionService(repo=repo, clock=_Clock())
        action_id = f"act_{uuid.uuid4()}"
        action = service.open_action(
            action_id=action_id,
            tenant_id=self._tenant_id,
            run_id=run_id,
            invocation_id=None,
            requested_by={"type": "user", "id": user_id},
            tool_ref=f"oauth:{connection_id}",
            input_digest=hashlib.sha256(",".join(sorted(scopes)).encode()).hexdigest(),
            effect_class=EffectClass.OAUTH_SCOPE,
            policy_decision_id=f"pd_{uuid.uuid4()}",
            idempotency_key=f"oauth-scope:{connection_id}:{uuid.uuid4()}",
            summary=f"Allow sign-in with scopes: {', '.join(scopes) or 'default'}",
        )
        action = service.authorize(action, needs_approval=True, expires_at=expires_at)
        service.request_approval(
            action,
            approval_id=f"apr_{uuid.uuid4()}",
            interrupt_id=None,
            reason="oauth-scope",
            approver_scope={"rule": "starter", "user_id": user_id},
        )
        return action_id


class TargetAuthRepository(_TableAdapter):
    """A target first sign-in session (domain/target_auth.py), keyed by a hash of
    its session reference, expiring by TTL a day after its 10 minutes."""

    def __init__(self, table_name: str | None = None, *, tenant_id: str, table: Any = None) -> None:
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id

    def _key(self, session_ref: str) -> tuple[str, str]:
        import hashlib

        return (
            f"TENANT#{self._tenant_id}",
            f"TARGET-AUTH#{hashlib.sha256(session_ref.encode()).hexdigest()}",
        )

    def put(self, record: dict[str, Any]) -> None:
        pk, sk = self._key(record["session_ref"])
        at = datetime.fromisoformat(str(record["expires_at"]).replace("Z", "+00:00"))
        self._put(
            {
                "PK": pk,
                "SK": sk,
                "record_type": "fabric_target_auth",
                **record,
                "ttl": int(at.timestamp()) + 86400,
            }
        )

    def get(self, session_ref: str) -> dict[str, Any] | None:
        item = self._get(*self._key(session_ref))
        return strip_dynamo_keys(item) if item else None

    def delete(self, session_ref: str) -> None:
        pk, sk = self._key(session_ref)
        self.table.delete_item(Key={"PK": pk, "SK": sk})


class TargetVault:
    """CompleteResourceTokenAuth for a gateway target's own sign-in."""

    def __init__(self, client: Any = None) -> None:
        self._client = client

    def complete_target(self, *, session_uri: str, gateway_user_id: str) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        if self._client is None:
            import boto3

            self._client = boto3.client("bedrock-agentcore")
        try:
            self._client.complete_resource_token_auth(
                sessionUri=session_uri, userIdentifier={"userId": gateway_user_id}
            )
        except (ClientError, BotoCoreError) as exc:
            raise VaultUnavailable() from exc


def target_auth_service(tenant_id: str, table_name: str) -> Any:
    from domain.target_auth import TargetAuthService

    return TargetAuthService(
        TargetAuthRepository(table_name, tenant_id=tenant_id), vault=TargetVault(), clock=_now
    )


def service(tenant_id: str, table_name: str) -> OAuthConnectionService:
    from domain.policy import PolicyService
    from infra.fabric_repositories import PolicyRepository

    policy = PolicyService(PolicyRepository(table_name), clock=_now, models=None)
    return OAuthConnectionService(
        ConnectionRepository(table_name, tenant_id=tenant_id),
        vault=TokenVault(),
        actions=ScopeActions(table_name, tenant_id=tenant_id),
        profiles=ServerProfiles(table_name, tenant_id=tenant_id),
        clock=_now,
        ids=lambda: uuid.uuid4().hex[:16],
        new_nonce=lambda: secrets.token_urlsafe(32),
        approval_list=lambda tid: [
            getattr(e, "value", e)
            for e in policy.get_effective_policy(tid).approval_required_actions
        ],
    )

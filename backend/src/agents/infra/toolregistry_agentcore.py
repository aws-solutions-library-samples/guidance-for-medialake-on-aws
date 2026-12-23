"""ToolRegistry's AWS adapter.

For a registered server it creates, in order, and registers each with the
runtime resource registry under service ``agents``:

1. the bring-your-own credential secret ``{prefix}-{env}-agents-cred-{id}``,
   holding ``{"value": <key or client secret>}``, with a resource policy that
   lets only AgentCore Identity read it;
2. the API-key or OAuth2 credential provider ``{prefix}-{env}-cp-{id}``,
   pointing at that secret (``EXTERNAL``); a user-delegated provider's
   ``callbackUrl`` comes back from the create answer;
3. the MCP server gateway target ``s-{serverKey}`` on the internal gateway,
   with exactly ``[Idempotency-Key]`` allowlisted.

It never reads a secret value. Retire deletes in the reverse dependency order
(target, provider, secret) and deregisters each. ``list_target_tools`` lists
the gateway's tools as the signed-in caller and keeps this target's own, which
is how the registration scan reads the inventory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from infra.oauth_settings import return_url as _return_url

from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

_logger = Logger(child=True)

SERVICE = "agents"
#: An MCP server target forwards only this header.
TARGET_HEADERS = ["Idempotency-Key"]
_READY_WAIT_SECONDS = 20
_SECRET_JSON_KEY = "value"  # lambda-security: not-a-secret (the JSON key a secret is read from)
#: AgentCore target ids are 10 alphanumerics; a name is s-{serverKey}.
_TARGET_ID = re.compile(r"[0-9a-zA-Z]{10}")


class TargetNotReady(Exception):
    """The gateway target did not reach READY; its reasons go to the report."""

    def __init__(self, status: str, reasons: list[str]) -> None:
        super().__init__(status)
        self.status = status
        self.reasons = reasons


class ToolRegistryAgentCore:
    def __init__(
        self,
        *,
        tenant_id: str,
        gateway_id: str | None = None,
        gateway_url: str | None = None,
        control: Any = None,
        secrets: Any = None,
        registry: RuntimeResourceRegistry | None = None,
        account_id: str | None = None,
        region: str | None = None,
        sleep: Any = time.sleep,
    ) -> None:
        self._tenant_id = tenant_id
        self._gateway_id = gateway_id or os.environ.get("AGENTS_GATEWAY_ID", "")
        self._gateway_url = gateway_url or os.environ.get("AGENTS_GATEWAY_URL", "")
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._control = control
        self._secrets = secrets
        self._registry = registry
        self._account = account_id
        self._sleep = sleep

    # -- clients -------------------------------------------------------------

    @property
    def control(self) -> Any:
        if self._control is None:
            self._control = boto3.client("bedrock-agentcore-control", region_name=self._region)
        return self._control

    @property
    def secrets(self) -> Any:
        if self._secrets is None:
            self._secrets = boto3.client("secretsmanager", region_name=self._region)
        return self._secrets

    @property
    def registry(self) -> RuntimeResourceRegistry:
        if self._registry is None:
            self._registry = RuntimeResourceRegistry(os.environ.get("AGENTS_TABLE_NAME", ""))
        return self._registry

    def _account_id(self) -> str:
        if self._account is None:
            self._account = boto3.client("sts").get_caller_identity()["Account"]
        return self._account

    def _register(
        self,
        resource_type: ResourceType,
        physical_id: str,
        *,
        arn: str = "",
        server_id: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.registry.register(
            tenant_id=self._tenant_id,
            service=SERVICE,
            resource_type=resource_type,
            physical_id=physical_id,
            arn=arn,
            region=self._region,
            parent_entity_id=server_id,
            extra=extra or {},
        )

    # -- 1. the credential secret -----------------------------------

    def write_secret(self, profile: Any, value: str, *, server_id: str) -> str:
        """Create (or find) the BYOS secret, write ``value``, set its policy; return its ARN."""
        name = profile.credential_secret_name
        body = json.dumps({_SECRET_JSON_KEY: value})
        try:
            arn = self.secrets.create_secret(Name=name, SecretString=body)["ARN"]
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ResourceExistsException":
                raise
            arn = self.secrets.describe_secret(SecretId=name)["ARN"]
            self.secrets.put_secret_value(SecretId=arn, SecretString=body)
        # Registered before anything else can fail, so no secret is orphaned.
        self._register(ResourceType.SECRET, name, arn=arn, server_id=server_id)
        self.secrets.put_resource_policy(
            SecretId=arn,
            ResourcePolicy=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Sid": "AgentCoreIdentityReadsOnly",
                            "Effect": "Allow",
                            "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                            "Action": "secretsmanager:GetSecretValue",
                            "Resource": "*",
                            "Condition": {
                                "StringEquals": {"aws:SourceAccount": self._account_id()}
                            },
                        }
                    ],
                }
            ),
        )
        return arn

    def rotate_secret(self, profile: Any, value: str) -> None:
        """A key or client-secret rotation: PutSecretValue only."""
        self.secrets.put_secret_value(
            SecretId=profile.credential_secret_arn or profile.credential_secret_name,
            SecretString=json.dumps({_SECRET_JSON_KEY: value}),
        )

    # -- 2. the credential provider -----------------------------------------

    def create_provider(self, profile: Any, *, secret_arn: str, server_id: str) -> dict[str, Any]:
        """Create (or find) the provider; return ``{arn, callbackUrl}``."""
        name = profile.credential_provider_name
        kind = getattr(profile.kind, "value", profile.kind)
        secret_config = {"secretId": secret_arn, "jsonKey": _SECRET_JSON_KEY}
        try:
            if kind == "api-key":
                answer = self.control.create_api_key_credential_provider(
                    name=name, apiKeySecretSource="EXTERNAL", apiKeySecretConfig=secret_config
                )
            else:
                if profile.discovery_url:
                    discovery: dict[str, Any] = {"discoveryUrl": profile.discovery_url}
                else:
                    discovery = {
                        "authorizationServerMetadata": {
                            "issuer": profile.issuer,
                            "authorizationEndpoint": profile.authorization_endpoint,
                            "tokenEndpoint": profile.token_endpoint,
                        }
                    }
                answer = self.control.create_oauth2_credential_provider(
                    name=name,
                    credentialProviderVendor="CustomOauth2",
                    oauth2ProviderConfigInput={
                        "customOauth2ProviderConfig": {
                            "oauthDiscovery": discovery,
                            "clientId": profile.client_id,
                            "clientSecretSource": "EXTERNAL",
                            "clientSecretConfig": secret_config,
                        }
                    },
                )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in (
                "ConflictException",
                "ValidationException",
            ) or ("exist" not in str(exc).lower()):
                raise
            # A retried step: read the existing provider (never its secret).
            if kind == "api-key":
                answer = self.control.get_api_key_credential_provider(name=name)
            else:
                answer = self.control.get_oauth2_credential_provider(name=name)
        arn = answer.get("credentialProviderArn", "")
        self._register(
            ResourceType.CREDENTIAL_PROVIDER,
            name,
            arn=arn,
            server_id=server_id,
            extra={"provider_kind": "api_key" if kind == "api-key" else "oauth2"},
        )
        return {"arn": arn, "callbackUrl": answer.get("callbackUrl")}

    # -- 3. the gateway target ----------------------------------------------

    def create_target(
        self, server: Any, profile: Any, *, provider_arn: str | None, wait: bool = True
    ) -> str:
        """Create the s-{serverKey} target; wait for READY when asked; return its id.

        The register route does not wait: the health worker finishes the
        validation once the target is READY.
        """
        config = None
        kind = getattr(getattr(profile, "kind", None), "value", getattr(profile, "kind", None))
        if kind == "api-key":
            config = [
                {
                    "credentialProviderType": "API_KEY",
                    "credentialProvider": {
                        "apiKeyCredentialProvider": {
                            "providerArn": provider_arn,
                            "credentialParameterName": profile.api_key_header_name,
                            "credentialLocation": "HEADER",
                            **(
                                {"credentialPrefix": profile.api_key_prefix}
                                if profile.api_key_prefix
                                else {}
                            ),
                        }
                    },
                }
            ]
        elif kind in ("m2m", "user-delegated"):
            config = [
                {
                    "credentialProviderType": "OAUTH",
                    "credentialProvider": {
                        "oauthCredentialProvider": {
                            "providerArn": provider_arn,
                            "scopes": list(profile.scopes or []),
                            "grantType": "CLIENT_CREDENTIALS"
                            if kind == "m2m"
                            else "AUTHORIZATION_CODE",
                            # A user's consent returns to the UI landing route.
                            **(
                                {"defaultReturnUrl": _return_url()}
                                if kind == "user-delegated"
                                else {}
                            ),
                        }
                    },
                }
            ]
        kwargs: dict[str, Any] = {
            "gatewayIdentifier": self._gateway_id,
            "name": server.gateway_target_name,
            "description": f"MCP server {server.server_id}",
            # 33 to 256 characters; one per server, so a retried create is the same call.
            "clientToken": hashlib.sha256(f"target#{server.server_id}".encode()).hexdigest(),
            "targetConfiguration": {"mcp": {"mcpServer": {"endpoint": server.endpoint}}},
            "metadataConfiguration": {"allowedRequestHeaders": list(TARGET_HEADERS)},
        }
        if config:
            kwargs["credentialProviderConfigurations"] = config
        try:
            target_id = self.control.create_gateway_target(**kwargs)["targetId"]
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConflictException":
                raise
            target_id = self._find_target(server.gateway_target_name)
        self._register(
            ResourceType.GATEWAY_TARGET,
            target_id,
            server_id=server.server_id,
            extra={"gateway_id": self._gateway_id},
        )
        if wait:
            self.wait_ready(target_id)
        return target_id

    def _target_named(self, name: str) -> str | None:
        try:
            return self._find_target(name)
        except LookupError:
            return None

    def _find_target(self, name: str) -> str:
        token = None
        while True:
            page = self.control.list_gateway_targets(
                gatewayIdentifier=self._gateway_id, **({"nextToken": token} if token else {})
            )
            for item in page.get("items", []):
                if item.get("name") == name:
                    return item["targetId"]
            token = page.get("nextToken")
            if not token:
                raise LookupError(f"no target named {name}")

    def wait_ready(self, target_id: str) -> None:
        deadline = time.monotonic() + _READY_WAIT_SECONDS
        while True:
            target = self.control.get_gateway_target(
                gatewayIdentifier=self._gateway_id, targetId=target_id
            )
            status = target.get("status", "")
            if status == "READY":
                return
            if (
                status in ("FAILED", "UPDATE_UNSUCCESSFUL", "SYNCHRONIZE_UNSUCCESSFUL")
                or time.monotonic() > deadline
            ):
                raise TargetNotReady(status, [str(r) for r in target.get("statusReasons") or []])
            self._sleep(1.5)

    def target_status(self, target_id: str) -> tuple[str, list[str]]:
        target = self.control.get_gateway_target(
            gatewayIdentifier=self._gateway_id, targetId=target_id
        )
        return target.get("status", ""), [str(r) for r in target.get("statusReasons") or []]

    def target_authorization(self, target_id: str) -> tuple[str, dict[str, Any]]:
        """A user-delegated target's status and its first sign-in link (oauth2
        authorizationUrl and userId) while it is CREATE_PENDING_AUTH."""
        target = self.control.get_gateway_target(
            gatewayIdentifier=self._gateway_id, targetId=target_id
        )
        oauth = ((target.get("authorizationData") or {}).get("oauth2")) or {}
        return target.get("status", ""), {
            "authorizationUrl": oauth.get("authorizationUrl"),
            "userId": oauth.get("userId"),
        }

    def synchronize(self, target_id: str) -> None:
        self.control.synchronize_gateway_targets(
            gatewayIdentifier=self._gateway_id, targetIdList=[target_id]
        )

    # -- the scan: the target's tools as the caller sees them --------

    def list_target_tools(self, target_name: str, bearer: str) -> dict[str, Any]:
        """MCP initialize + tools/list on the gateway; this target's tools only."""
        import requests

        headers = {
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        init = requests.post(
            self._gateway_url,
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "medialake-tool-registry", "version": "1"},
                },
            },
            timeout=15,
        )
        init.raise_for_status()
        session = init.headers.get("Mcp-Session-Id")
        if session:
            headers["Mcp-Session-Id"] = session
        prefix = f"{target_name}___"
        tools: list[dict[str, Any]] = []
        cursor = None
        for page_no in range(2, 50):
            params = {"cursor": cursor} if cursor else {}
            answer = requests.post(
                self._gateway_url,
                headers=headers,
                json={"jsonrpc": "2.0", "id": page_no, "method": "tools/list", "params": params},
                timeout=15,
            )
            answer.raise_for_status()
            result = _rpc_result(answer)
            for tool in result.get("tools") or []:
                name = str(tool.get("name") or "")
                if name.startswith(prefix):
                    tools.append({**tool, "name": name[len(prefix) :]})
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return {"protocolVersion": _rpc_result(init).get("protocolVersion"), "tools": tools}

    # -- retire ----------------------------------------------

    def teardown(self, steps: list[tuple[str, str]], *, provider_kind: str | None) -> list[str]:
        """Delete in the order given (target, provider, secret); deregister each."""
        done: list[str] = []
        for kind, physical_id in steps:
            try:
                if kind == "gateway_target":
                    rtype = ResourceType.GATEWAY_TARGET
                    if not _TARGET_ID.fullmatch(physical_id):
                        # A registration that failed early stored no target id.
                        found = self._target_named(physical_id)
                        if found is None:
                            done.append(kind)
                            continue
                        physical_id = found
                    self.control.delete_gateway_target(
                        gatewayIdentifier=self._gateway_id, targetId=physical_id
                    )
                elif kind == "credential_provider":
                    if provider_kind == "api-key":
                        self.control.delete_api_key_credential_provider(name=physical_id)
                    else:
                        self.control.delete_oauth2_credential_provider(name=physical_id)
                    rtype = ResourceType.CREDENTIAL_PROVIDER
                else:
                    self.secrets.delete_secret(
                        SecretId=physical_id, ForceDeleteWithoutRecovery=True
                    )
                    rtype = ResourceType.SECRET
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") not in (
                    "ResourceNotFoundException",
                    "NotFoundException",
                ):
                    raise
                rtype = {
                    "gateway_target": ResourceType.GATEWAY_TARGET,
                    "credential_provider": ResourceType.CREDENTIAL_PROVIDER,
                }.get(kind, ResourceType.SECRET)
            self.registry.deregister(
                tenant_id=self._tenant_id,
                service=SERVICE,
                resource_type=rtype,
                physical_id=physical_id,
            )
            done.append(kind)
        return done


def _rpc_result(response: Any) -> dict[str, Any]:
    """The JSON-RPC result from a JSON or an SSE answer."""
    text = response.text or ""
    if "text/event-stream" in (response.headers.get("Content-Type") or ""):
        for line in text.splitlines():
            if line.startswith("data:"):
                body = json.loads(line[5:].strip())
                break
        else:
            body = {}
    else:
        body = json.loads(text) if text else {}
    if "error" in body:
        raise RuntimeError(f"MCP error {body['error'].get('code')}")
    result = body.get("result") or {}
    if result.get("isError"):
        # An interceptor refusal is an error result, not an empty inventory.
        code = (result.get("structuredContent") or {}).get("code")
        raise RuntimeError(f"MCP error result {code}")
    return result

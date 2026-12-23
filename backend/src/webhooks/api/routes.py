"""Routes for the webhooks management API (``/webhooks`` on the shared REST API).

Every route resolves the caller's tenant from the token (``get_current_context``) and
checks its capability server-side as well as at the authorizer. Responses are already
camelCase — user-chosen keys (mapped field names, verifier config) must not be
case-converted — so ``convert_case=False`` throughout.
"""

from __future__ import annotations

import base64
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from shared_utilities import error_response, get_current_context, json_response

try:  # package import (tests) vs Lambda-flat (runtime)
    from webhooks.domain.management import (
        CreateCallback,
        CreateConnectorEndpoint,
        CreateEndpoint,
        ManagementError,
        ManagementService,
        UpdateConnectorEndpoint,
        UpdateEndpoint,
        endpoint_view,
    )
    from webhooks.domain.models import TenantWebhookSettings
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.management import (
        CreateCallback,
        CreateConnectorEndpoint,
        CreateEndpoint,
        ManagementError,
        ManagementService,
        UpdateConnectorEndpoint,
        UpdateEndpoint,
        endpoint_view,
    )
    from domain.models import TenantWebhookSettings

logger = Logger(child=True)

__all__ = ["register_routes"]

#: The test console takes a sample request; bounded well under API Gateway's 10 MB.
MAX_TEST_BODY_BYTES = 256 * 1024


class _Req(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)


class RotateRequest(_Req):
    ref: str = Field(min_length=1, max_length=64)
    grace_seconds: int = Field(default=3600)
    #: A provider-issued value; omit to have one generated.
    value: str | None = Field(default=None, max_length=4096)


class TestRequest(_Req):
    headers: dict[str, str] = Field(default_factory=dict, max_length=64)
    body: str = Field(default="", max_length=MAX_TEST_BODY_BYTES * 2)
    body_encoding: str = Field(default="utf8", pattern="^(utf8|base64)$")
    source_ip: str = Field(default="203.0.113.10", max_length=64)
    skip_auth: bool = False


class SettingsRequest(_Req):
    enabled: bool = True
    allowed_verifiers: list[str] | None = Field(default=None, max_length=32)
    allow_url_secret_auth: bool = False
    require_signature: bool = False
    max_endpoints: int = Field(default=500, ge=0, le=10_000)
    rate_per_endpoint_rps: int | None = Field(default=None, ge=1, le=1000)
    rate_per_tenant_rps: int | None = Field(default=None, ge=1, le=10_000)
    default_ip_allowlist: list[str] = Field(default_factory=list, max_length=64)
    delivery_retention_days: int | None = Field(default=None, ge=1, le=365)


def _ok(data: Any, status: int = 200):
    return json_response(data=data, status_code=status, convert_case=False)


def _settings_view(settings: TenantWebhookSettings) -> dict[str, Any]:
    data = settings.model_dump(mode="json", by_alias=True)
    if data.get("allowedVerifiers") is not None:
        data["allowedVerifiers"] = sorted(data["allowedVerifiers"])
    return data


def register_routes(
    app: APIGatewayRestResolver,
    service_factory,
    base_url_factory,
) -> None:
    """Register every /webhooks route. Factories are lazy so imports stay side-effect free."""

    def _deny(permission: str):
        return error_response(
            status_code=403, code="FORBIDDEN", message=f"{permission} is required"
        )

    def _parse(model: type[BaseModel]) -> BaseModel:
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError  # noqa: PLC0415

        try:
            return model.model_validate(app.current_event.json_body or {})
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            where = ".".join(str(p) for p in first.get("loc", []))
            raise BadRequestError(f"{where}: {first.get('msg', 'invalid')}") from None
        except ValueError:
            raise BadRequestError("request body must be JSON") from None

    def _error(exc: ManagementError):
        return error_response(status_code=exc.status, code=exc.code.upper(), message=str(exc))

    def _service() -> ManagementService:
        return service_factory()

    def _created_view(created, status: int):
        view = endpoint_view(created.endpoint, base_url_factory())
        if created.revealed:
            # Shown once. The UI must tell the user to copy it now.
            view["revealedSecrets"] = created.revealed
        return _ok(view, status)

    # --- endpoints --------------------------------------------------------------

    @app.get("/webhooks")
    def list_endpoints():
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:list"):
            return _deny("webhooks:list")
        query = app.current_event.query_string_parameters or {}
        try:
            limit = int(query.get("limit") or 50)
        except ValueError:
            limit = 50
        items, cursor = _service().list(
            ctx.tenant_id,
            kind=query.get("kind") or None,
            pipeline_id=query.get("pipelineId") or None,
            trigger_instance_id=query.get("triggerInstanceId") or None,
            limit=max(1, min(limit, 100)),
            cursor=query.get("cursor") or None,
        )
        base = base_url_factory()
        return _ok({"items": [endpoint_view(e, base) for e in items], "nextCursor": cursor})

    @app.post("/webhooks")
    def create_endpoint():
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:create"):
            return _deny("webhooks:create")
        request = _parse(CreateEndpoint)
        try:
            created = _service().create(ctx.tenant_id, ctx.user_id, request)
        except ManagementError as exc:
            return _error(exc)
        return _created_view(created, 200 if created.existing else 201)

    # Static paths before the dynamic /webhooks/<id> routes.
    @app.post("/webhooks/callbacks")
    def create_callback():
        """A single-use URL resuming one parked async job (pipeline nodes, over SigV4)."""
        ctx = get_current_context()
        # Service principals only (the pipeline-node and models-api identities, over
        # SigV4). A tenant admin's ``*:*`` satisfies the permission by wildcard, and a
        # human has no reason to mint a URL that resumes a parked job — least of all a
        # URL-only one (Higgsfield, AudioShake), which anyone holding the URL can call.
        if not getattr(ctx, "is_service", False) or not ctx.has_permission(
            "webhooks.callbacks:create"
        ):
            return _deny("webhooks.callbacks:create")
        request = _parse(CreateCallback)
        try:
            created = _service().create_callback(ctx.tenant_id, ctx.user_id, request)
        except ManagementError as exc:
            return _error(exc)
        endpoint = created.endpoint
        data = {
            "endpointId": endpoint.endpoint_id,
            "url": endpoint_view(endpoint, base_url_factory())["url"],
            "expiresAt": endpoint.expires_at,
        }
        if created.revealed:
            data["revealedSecrets"] = created.revealed
        return _ok(data, 201)

    # Connector endpoints: minted and changed only by the connectors service (SigV4 as
    # ``connectors-service``). A tenant admin's ``*:*`` satisfies the capability by
    # wildcard, so the service check is what keeps the record — whose queue, secret and
    # policy the ingress trusts — out of every user's reach.
    def _connector_caller(permission: str):
        ctx = get_current_context()
        if not getattr(ctx, "is_service", False) or not ctx.has_permission(permission):
            return ctx, _deny(permission)
        return ctx, None

    def _connector_view(endpoint) -> dict[str, Any]:
        return {
            "endpointId": endpoint.endpoint_id,
            "url": endpoint_view(endpoint, base_url_factory())["url"],
            "status": endpoint.status.value,
            "connectorId": endpoint.target.connector_id,
            "profileContext": endpoint.profile_context.present(),
        }

    @app.post("/webhooks/connector-endpoints")
    def create_connector_endpoint():
        ctx, denied = _connector_caller("webhooks.connectors:create")
        if denied:
            return denied
        request = _parse(CreateConnectorEndpoint)
        try:
            created = _service().create_connector_endpoint(ctx.tenant_id, ctx.user_id, request)
        except ManagementError as exc:
            return _error(exc)
        return _ok(_connector_view(created.endpoint), 200 if created.existing else 201)

    @app.patch("/webhooks/connector-endpoints/<endpoint_id>")
    def update_connector_endpoint(endpoint_id: str):
        ctx, denied = _connector_caller("webhooks.connectors:update")
        if denied:
            return denied
        request = _parse(UpdateConnectorEndpoint)
        try:
            updated = _service().update_connector_endpoint(
                ctx.tenant_id, ctx.user_id, endpoint_id, request
            )
        except ManagementError as exc:
            return _error(exc)
        return _ok(_connector_view(updated.endpoint))

    @app.delete("/webhooks/connector-endpoints/<endpoint_id>")
    def delete_connector_endpoint(endpoint_id: str):
        ctx, denied = _connector_caller("webhooks.connectors:delete")
        if denied:
            return denied
        try:
            _service().delete_connector_endpoint(ctx.tenant_id, ctx.user_id, endpoint_id)
        except ManagementError as exc:
            return _error(exc)
        return _ok({"endpointId": endpoint_id, "status": "revoked"})

    @app.get("/webhooks/settings")
    def get_settings():
        ctx = get_current_context()
        if not ctx.has_permission("webhooks.settings:read"):
            return _deny("webhooks.settings:read")
        return _ok(_settings_view(_service().get_settings(ctx.tenant_id)))

    @app.put("/webhooks/settings")
    def put_settings():
        ctx = get_current_context()
        if not ctx.has_permission("webhooks.settings:update"):
            return _deny("webhooks.settings:update")
        request = _parse(SettingsRequest)
        data = request.model_dump()
        if data.get("allowed_verifiers") is not None:
            data["allowed_verifiers"] = frozenset(data["allowed_verifiers"])
        try:
            saved = _service().put_settings(
                ctx.tenant_id, ctx.user_id, TenantWebhookSettings.model_validate(data)
            )
        except ManagementError as exc:
            return _error(exc)
        return _ok(_settings_view(saved))

    @app.get("/webhooks/<endpoint_id>")
    def get_endpoint(endpoint_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:read"):
            return _deny("webhooks:read")
        try:
            endpoint = _service().get(ctx.tenant_id, endpoint_id)
        except ManagementError as exc:
            return _error(exc)
        return _ok(endpoint_view(endpoint, base_url_factory()))

    @app.patch("/webhooks/<endpoint_id>")
    def update_endpoint(endpoint_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:update"):
            return _deny("webhooks:update")
        request = _parse(UpdateEndpoint)
        try:
            updated = _service().update(ctx.tenant_id, ctx.user_id, endpoint_id, request)
        except ManagementError as exc:
            return _error(exc)
        return _created_view(updated, 200)

    @app.delete("/webhooks/<endpoint_id>")
    def delete_endpoint(endpoint_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:delete"):
            return _deny("webhooks:delete")
        try:
            _service().revoke(ctx.tenant_id, ctx.user_id, endpoint_id)
        except ManagementError as exc:
            return _error(exc)
        return _ok({"endpointId": endpoint_id, "status": "revoked"})

    @app.post("/webhooks/<endpoint_id>/rotate")
    def rotate_secret(endpoint_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:update"):
            return _deny("webhooks:update")
        request = _parse(RotateRequest)
        try:
            rotated = _service().rotate(
                ctx.tenant_id,
                ctx.user_id,
                endpoint_id,
                ref=request.ref,
                grace_seconds=request.grace_seconds,
                value=request.value,
            )
        except ManagementError as exc:
            return _error(exc)
        return _created_view(rotated, 200)

    @app.post("/webhooks/<endpoint_id>/test")
    def test_endpoint(endpoint_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:update"):
            return _deny("webhooks:update")
        request = _parse(TestRequest)
        try:
            body = (
                base64.b64decode(request.body, validate=True)
                if request.body_encoding == "base64"
                else request.body.encode("utf-8")
            )
        except ValueError:
            return error_response(status_code=400, code="BAD_REQUEST", message="invalid base64")
        if len(body) > MAX_TEST_BODY_BYTES:
            return error_response(
                status_code=413, code="PAYLOAD_TOO_LARGE", message="sample body too large"
            )
        try:
            result = _service().test(
                ctx.tenant_id,
                endpoint_id,
                headers=request.headers,
                body=body,
                source_ip=request.source_ip,
                skip_auth=request.skip_auth,
            )
        except ManagementError as exc:
            return _error(exc)
        return _ok(result)

    @app.get("/webhooks/<endpoint_id>/deliveries")
    def list_deliveries(endpoint_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:read"):
            return _deny("webhooks:read")
        query = app.current_event.query_string_parameters or {}
        try:
            limit = int(query.get("limit") or 50)
        except ValueError:
            limit = 50
        try:
            items, cursor = _service().deliveries(
                ctx.tenant_id, endpoint_id, limit=limit, cursor=query.get("cursor") or None
            )
        except ManagementError as exc:
            return _error(exc)
        except ValueError:
            return error_response(status_code=400, code="BAD_REQUEST", message="invalid cursor")
        return _ok(
            {
                "items": [{k: v for k, v in i.items() if not k.startswith("body")} for i in items],
                "nextCursor": cursor,
            }
        )

    @app.post("/webhooks/<endpoint_id>/deliveries/<delivery_id>/replay")
    def replay_delivery(endpoint_id: str, delivery_id: str):
        ctx = get_current_context()
        if not ctx.has_permission("webhooks:update"):
            return _deny("webhooks:update")
        try:
            result = _service().replay(ctx.tenant_id, ctx.user_id, endpoint_id, delivery_id)
        except ManagementError as exc:
            return _error(exc)
        return _ok(result, 202)

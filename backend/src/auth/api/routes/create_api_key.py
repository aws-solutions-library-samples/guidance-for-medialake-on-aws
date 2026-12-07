"""POST /auth/api-keys — Issue a new tenant-scoped API key."""

from aws_lambda_powertools import Tracer
from handler import app
from routes import build_service
from serializers import ONE_TIME_KEY_WARNING, serialize_created_api_key

from models import CreateApiKeyRequest
from shared_utilities import get_current_context, json_response, parse_request_body

tracer = Tracer()


@app.post("/auth/api-keys")
@tracer.capture_method
def create_api_key():
    """Create an API key, returning the plaintext secret exactly once.

    The tenant is taken from the request context (never the body); only the
    SHA-256 hash of the secret is persisted.
    """
    ctx = get_current_context()
    body = parse_request_body(app, CreateApiKeyRequest)

    service = build_service(actor_permissions=ctx.permissions)
    record, plaintext = service.create_key(
        tenant_id=ctx.tenant_id,
        name=body.name,
        expires_at=body.expires_at,
        allowed_actions=body.allowed_actions,
        allowed_resources=body.allowed_resources,
        allowed_ips=body.allowed_ips,
        rate_limit=body.rate_limit,
        user_id=ctx.user_id,
    )

    return json_response(
        data=serialize_created_api_key(record, plaintext),
        status_code=201,
        meta={"warning": ONE_TIME_KEY_WARNING},
    )

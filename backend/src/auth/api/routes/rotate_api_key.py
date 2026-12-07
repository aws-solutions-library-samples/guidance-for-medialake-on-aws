"""POST /auth/api-keys/<key_id>/rotate — Rotate an API key with a grace window."""

from aws_lambda_powertools import Tracer
from domain.services import DEFAULT_GRACE_HOURS
from handler import app
from routes import build_service
from serializers import ONE_TIME_KEY_WARNING, serialize_created_api_key

from models import RotateApiKeyRequest
from shared_utilities import get_current_context, json_response, parse_request_body

tracer = Tracer()


@app.post("/auth/api-keys/<key_id>/rotate")
@tracer.capture_method
def rotate_api_key(key_id: str):
    """Rotate an API key.

    Issues a new secret inheriting the old key's tenant + capability scope. Both
    keys stay valid during the grace window; the old key auto-revokes when the
    window elapses. Returns the new plaintext exactly once.
    """
    ctx = get_current_context()

    # Body is optional; default the grace window if absent or empty.
    raw_body = app.current_event.body
    if raw_body:
        body = parse_request_body(app, RotateApiKeyRequest)
        grace_hours = body.grace_hours if body.grace_hours is not None else DEFAULT_GRACE_HOURS
    else:
        grace_hours = DEFAULT_GRACE_HOURS

    service = build_service(actor_permissions=ctx.permissions)
    record, plaintext = service.rotate_key(
        ctx.tenant_id,
        key_id,
        user_id=ctx.user_id,
        grace_hours=grace_hours,
    )

    return json_response(
        data=serialize_created_api_key(record, plaintext),
        status_code=201,
        meta={"warning": ONE_TIME_KEY_WARNING},
    )

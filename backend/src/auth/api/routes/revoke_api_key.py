"""DELETE /auth/api-keys/<key_id> — Revoke an API key (permanent)."""

from aws_lambda_powertools import Tracer
from handler import app
from routes import build_service

from shared_utilities import get_current_context, no_content_response

tracer = Tracer()


@app.delete("/auth/api-keys/<key_id>")
@tracer.capture_method
def revoke_api_key(key_id: str):
    """Revoke an API key.

    Revocation is permanent — the key's status flips to ``revoked`` and it is
    rejected on its next authenticated request. Emits ``ApiKeyRevoked``.
    """
    ctx = get_current_context()

    service = build_service()
    service.revoke_key(ctx.tenant_id, key_id)

    return no_content_response()

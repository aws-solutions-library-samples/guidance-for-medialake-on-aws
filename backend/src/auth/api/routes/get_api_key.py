"""GET /auth/api-keys/<key_id> — Retrieve a single API key (metadata only)."""

from aws_lambda_powertools import Tracer
from handler import app
from routes import build_service
from serializers import serialize_api_key

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.get("/auth/api-keys/<key_id>")
@tracer.capture_method
def get_api_key(key_id: str):
    """Get one API key by id, scoped to the caller's tenant. Metadata only."""
    ctx = get_current_context()

    service = build_service()
    record = service.get_key(ctx.tenant_id, key_id)

    return json_response(data=serialize_api_key(record))

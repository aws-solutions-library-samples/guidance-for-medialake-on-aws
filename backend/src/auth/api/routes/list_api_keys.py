"""GET /auth/api-keys — List the tenant's API keys (metadata only)."""

from aws_lambda_powertools import Tracer
from handler import app
from routes import build_service
from serializers import serialize_api_key

from shared_utilities import get_current_context, paginated_response
from shared_utilities.exceptions import ValidationError

tracer = Tracer()

_DEFAULT_PAGE_SIZE = 20
_MAX_PAGE_SIZE = 100


def _parse_page_size(raw: str | None) -> int:
    """Parse+bound the ``pageSize`` query param, denying junk with a 400.

    An absent value defaults to 20; a non-numeric value or one outside
    ``1..100`` is a client error (``ValidationError`` → 400), never a 500 or an
    unbounded DynamoDB ``Limit``.
    """
    if raw is None:
        return _DEFAULT_PAGE_SIZE
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("pageSize must be an integer", field="pageSize") from exc
    if not (1 <= value <= _MAX_PAGE_SIZE):
        raise ValidationError(f"pageSize must be between 1 and {_MAX_PAGE_SIZE}", field="pageSize")
    return value


@app.get("/auth/api-keys")
@tracer.capture_method
def list_api_keys():
    """List API keys for the caller's tenant.

    Query params:
        cursor: opaque pagination cursor
        pageSize: items per page (default 20)
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    cursor = params.get("cursor")
    page_size = _parse_page_size(params.get("pageSize"))

    service = build_service()
    items, next_cursor = service.list_keys(ctx.tenant_id, cursor=cursor, page_size=page_size)

    return paginated_response(
        items=[serialize_api_key(k) for k in items],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )

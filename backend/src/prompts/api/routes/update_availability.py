"""POST /prompts/update-availability — bulk prompt version update-availability.

The prompt-plane producer of the shared :class:`UpdateAvailability` answer.
Given a page of ``{promptId, version}`` references (the integer
version a consumer pinned), returns one answer per reference in the shared shape,
keyed ``{promptId}@{version}`` so the client zips without positional bookkeeping.

Prompt versions are integers; the domain compute owns that (a published version
is immutable and additive, so an update is never "breaking"). A prompt whose
lookup fails answers ``no_lineage`` — the calm "nothing to say" — rather than
dropping the row, so a page renders whole.
"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from domain.update_availability import compute_prompt_update_availability
from handler import app, tracer

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest
from shared_utilities.update_availability import UpdateAvailability

logger = Logger(child=True)


class _Ref(BaseRequest):
    prompt_id: str
    version: int


class _Request(BaseRequest):
    refs: list[_Ref]


def _to_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@app.post("/prompts/update-availability")
@tracer.capture_method
def prompt_update_availability():
    """Answer update-availability for up to a page of prompt references."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    body = parse_request_body(app, _Request)
    service = create_service(ctx.tenant_id)

    seen: dict[str, dict] = {}
    for ref in body.refs:
        key = f"{ref.prompt_id}@{ref.version}"
        if key in seen:
            continue
        try:
            meta = service.get_prompt(ref.prompt_id)
            latest = _to_int(getattr(meta, "latest_published_version", None))
            answer = compute_prompt_update_availability(
                pinned_version=ref.version, latest_version=latest
            )
        except Exception:  # noqa: BLE001 — an unresolvable prompt is a row, not a 500
            answer = UpdateAvailability.no_lineage()

        row = answer.model_dump(mode="json", by_alias=True, exclude_none=True)
        row["promptId"] = ref.prompt_id
        row["ref"] = key
        seen[key] = row

    return json_response({"items": list(seen.values())}, convert_case=False)

"""POST /prompts/update-availability — bulk prompt version update-availability.

Given a page of references ``{promptId, range? | label? | version?}``, returns one
answer per reference in the shared :class:`UpdateAvailability` shape, keyed
``{promptId}@{reference}`` so the client zips without positional bookkeeping. A
range is behind only when a newer major exists; a label or exact version also
when a newer minor or patch exists. A prompt whose lookup fails answers
``no_lineage`` rather than dropping the row, so a page renders whole.
"""

from aws_lambda_powertools import Logger
from deps import create_service, require_permission
from domain.errors import AmbiguousPromptReferenceError, PromptNotFoundError
from domain.update_availability import compute_prompt_update_availability
from handler import app, tracer
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest
from shared_utilities.update_availability import UpdateAvailability

logger = Logger(child=True)


class _Ref(BaseRequest):
    prompt_id: str
    version: str | None = None
    label: str | None = None
    range: str | None = None

    @property
    def key(self) -> str:
        return f"{self.prompt_id}@{self.version or self.label or self.range or 'latest'}"


#: One page of bindings per call: a canvas asks for the prompts it shows.
MAX_REFS = 100


class _Request(BaseRequest):
    refs: list[_Ref] = Field(max_length=MAX_REFS)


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
        key = ref.key
        if key in seen:
            continue
        try:
            meta = service.get_prompt(service.resolve_prompt_id(ref.prompt_id))
            answer = compute_prompt_update_availability(
                range_=ref.range,
                label=ref.label,
                pinned_version=ref.version,
                labels=meta.labels,
                latest_version=meta.latest_version,
            )
        except (PromptNotFoundError, AmbiguousPromptReferenceError):
            # An unresolvable prompt is a row, not a 500; anything else (a store
            # read that failed) still propagates.
            answer = UpdateAvailability.no_lineage()

        row = answer.model_dump(mode="json", by_alias=True, exclude_none=True)
        row["promptId"] = ref.prompt_id
        row["ref"] = key
        seen[key] = row

    return json_response({"items": list(seen.values())}, convert_case=False)

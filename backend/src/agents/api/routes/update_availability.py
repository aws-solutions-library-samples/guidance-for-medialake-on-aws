"""POST /agents/skills/update-availability — bulk skill update-availability.

The agent-plane producer of the shared :class:`UpdateAvailability` answer.
Given a page of skill assignment references
``{skillId, selector, version}``, returns one answer per reference in the shared
shape, keyed ``{skillId}@{version}``.

Only a ``pinned`` assignment can lag; ``track_latest`` is current by
construction and the compute says so. A skill whose lookup fails answers
``no_lineage`` so a page renders whole.
"""

import os

from aws_lambda_powertools import Logger
from domain.skills_registry import visible_to
from domain.update_availability import compute_skill_update_availability
from handler import app, tracer
from infra.fabric_repositories import SkillRegistryRepository

from routes.registry import _skill_caller
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest
from shared_utilities.update_availability import UpdateAvailability

logger = Logger(child=True)

TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")


def _repo(tenant_id: str) -> SkillRegistryRepository:
    return SkillRegistryRepository(TABLE_NAME, tenant_id=tenant_id)


class _Ref(BaseRequest):
    skill_id: str
    selector: str = "pinned"
    version: str | None = None


class _Request(BaseRequest):
    refs: list[_Ref]


@app.post("/agents/skills/update-availability")
@tracer.capture_method
def skill_update_availability():
    """Answer update-availability for up to a page of skill assignments."""
    ctx = get_current_context()
    body = parse_request_body(app, _Request)
    repo = _repo(ctx.tenant_id)
    caller = _skill_caller(ctx)

    seen: dict[str, dict] = {}
    for ref in body.refs:
        key = f"{ref.skill_id}@{ref.version}"
        if key in seen:
            continue
        try:
            skill = repo.get_skill(ref.skill_id)
            if skill is not None and not visible_to(skill, caller):
                skill = None  # another user's or team's skill reads as unknown
            # Compared with the skill's default version.
            current = (skill.default_version or "") if skill else ""
            if not skill:
                answer = UpdateAvailability.no_lineage()
            else:
                answer = compute_skill_update_availability(
                    selector=ref.selector,
                    pinned_version=ref.version,
                    current_version=current,
                )
        except Exception:  # noqa: BLE001 — an unresolvable skill is a row, not a 500
            answer = UpdateAvailability.no_lineage()

        row = answer.model_dump(mode="json", by_alias=True, exclude_none=True)
        row["skillId"] = ref.skill_id
        row["ref"] = key
        seen[key] = row

    return json_response({"items": list(seen.values())})

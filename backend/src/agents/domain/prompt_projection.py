"""the PromptTemplateRef projection and the copy at publish.

``apply_event`` folds one prompts event into the projection: a published
version is added as selectable, a deprecated one stops being selectable, an
archived prompt hides every version, and a restore shows them again. Events
are deduplicated on ``event_id`` (delivery is at least once) and unknown
detail types and sources are ignored.

``PromptResolver.snapshots`` is what AgentRegistry and SkillRegistry call when
a version references prompt versions: each reference must be selectable in the
projection, and the content read from the prompts domain must carry the
digest the projection recorded. The copy is the content and its digest; runs
never read the prompts domain (cross-domain reads go through the prompts API).

Pure domain logic: the projection store and the prompts reader are injected.
"""

from __future__ import annotations

from typing import Any, Protocol

from .errors import UnprocessableError
from .models import PromptTemplateRef

PROMPTS_SOURCE = "media-lake.prompts"
CONSUMED = frozenset(
    {"PromptVersionPublished", "PromptVersionDeprecated", "PromptArchived", "PromptRestored"}
)


class PromptRefRefused(UnprocessableError):
    """422: a prompt reference is not selectable, or its content does not match."""


class ProjectionStore(Protocol):
    def get(self, tenant_id: str, prompt_id: str, version: int) -> PromptTemplateRef | None: ...
    def put(self, ref: PromptTemplateRef) -> None: ...
    def for_prompt(self, tenant_id: str, prompt_id: str) -> list[PromptTemplateRef]: ...
    def first_time(self, event_id: str) -> bool: ...


class PromptsReader(Protocol):
    def read_version(self, *, tenant_id: str, prompt_id: str, version: int) -> dict[str, Any]: ...


def apply_event(store: ProjectionStore, event: dict[str, Any]) -> bool:
    """Fold one event into the projection. Returns whether anything changed."""
    if event.get("source") != PROMPTS_SOURCE:
        return False
    detail_type = event.get("detail-type") or event.get("detail_type")
    if detail_type not in CONSUMED:
        return False
    detail = event.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    prompt_id = str(detail.get("prompt_id") or "")
    event_id = str(detail.get("event_id") or "")
    if not (tenant_id and prompt_id and event_id):
        return False
    if not store.first_time(event_id):
        return False

    if detail_type == "PromptVersionPublished":
        if not detail.get("content_digest") or not detail.get("version"):
            return False
        store.put(
            PromptTemplateRef(
                prompt_id=prompt_id,
                version=int(detail["version"]),
                tenant_id=tenant_id,
                team_id=detail.get("team_id"),
                name=str(detail.get("name") or ""),
                content_digest=str(detail["content_digest"]),
                category=detail.get("category"),
                published_at=str(detail.get("timestamp") or ""),
            )
        )
        return True
    if detail_type == "PromptVersionDeprecated":
        ref = store.get(tenant_id, prompt_id, int(detail.get("version") or 0))
        if ref is None or ref.deprecated:
            return False
        store.put(ref.model_copy(update={"deprecated": True}))
        return True
    archived = detail_type == "PromptArchived"
    changed = False
    for ref in store.for_prompt(tenant_id, prompt_id):
        if ref.archived != archived:
            store.put(ref.model_copy(update={"archived": archived}))
            changed = True
    return changed


class PromptResolver:
    """The copy made at agent and skill publish."""

    def __init__(
        self, *, projection: ProjectionStore, prompts: PromptsReader, tenant_id: str
    ) -> None:
        self._projection = projection
        self._prompts = prompts
        self._tenant_id = tenant_id

    def snapshots(self, refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        copies: list[dict[str, Any]] = []
        for raw in refs:
            prompt_id = str(raw.get("prompt_id") or raw.get("promptId") or "")
            try:
                version = int(raw.get("version"))
            except (TypeError, ValueError) as exc:
                raise PromptRefRefused(
                    "a prompt reference needs an integer version", field="promptRefs"
                ) from exc
            ref = self._projection.get(self._tenant_id, prompt_id, version)
            if ref is None or ref.status != "selectable":
                raise PromptRefRefused(
                    f"prompt {prompt_id} version {version} is not a selectable published version",
                    field="promptRefs",
                )
            content = dict(
                self._prompts.read_version(
                    tenant_id=self._tenant_id, prompt_id=prompt_id, version=version
                )
            )
            digest = content.pop("contentDigest", None) or content.pop("content_digest", None)
            if digest != ref.content_digest:
                raise PromptRefRefused(
                    f"prompt {prompt_id} version {version} does not match its published digest",
                    field="promptRefs",
                )
            copies.append(
                {
                    "prompt_id": prompt_id,
                    "version": version,
                    "name": ref.name,
                    "content_digest": ref.content_digest,
                    "content": content,
                }
            )
        return copies


def copy_prompts(
    resolver: PromptResolver | None, refs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The snapshots for a publish; a reference with no resolver configured is refused."""
    if not refs:
        return []
    if resolver is None:
        raise PromptRefRefused("prompt references are not available here", field="promptRefs")
    return resolver.snapshots(refs)

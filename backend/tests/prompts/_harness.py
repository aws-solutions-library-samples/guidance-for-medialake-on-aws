"""Shared helpers for the v3 service and route tests."""

from __future__ import annotations

from typing import Any

from domain.services import PromptService
from infra.repositories import PromptRepository

TEST_TENANT_ID = "t-test"
TEST_USER_ID = "u-test"

# A schema whose property names would be mangled by recursive case conversion.
USER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["shot_list", "max_tokens"],
    "properties": {
        "shot_list": {"type": "array", "items": {"type": "string"}},
        "max_tokens": {"type": "integer"},
        "camera_angle": {"type": "string", "enum": ["wide_shot", "close_up"]},
    },
}
LEAKY_KEYS = ("shotList", "maxTokens", "cameraAngle")


class FakeSchemaGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def resolve(
        self, *, block_id: str, major: int, allow_deprecated: bool = True
    ) -> dict[str, Any]:
        self.calls.append(
            {"block_id": block_id, "major": major, "allow_deprecated": allow_deprecated}
        )
        return USER_SCHEMA

    def resolve_block_fields(self, *, namespace: str, major: int | None, allow_deprecated: bool):
        return (
            f"blk-{namespace}",
            major or 3,
            [
                {"name": "headline", "type": "string", "description": "Headline"},
                {"name": "tone", "type": "enum", "enum": ["calm", "urgent"], "description": "Tone"},
            ],
        )


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def __call__(self, event: Any) -> None:
        self.events.append(event)

    def of(self, kind: str) -> list[Any]:
        return [e for e in self.events if type(e).__name__ == kind]


def make_service(
    ddb_resource, tenant_id: str = TEST_TENANT_ID, *, flags=None, **kw
) -> PromptService:
    repo = PromptRepository("test-prompts-table", tenant_id, dynamodb_resource=ddb_resource)
    publisher = RecordingPublisher()
    service = PromptService(
        repo,
        schema_gateway=kw.pop("schema_gateway", FakeSchemaGateway()),
        flag_reader=(lambda f: f in (flags or set())),
        event_publisher=publisher,
        **kw,
    )
    service.events = publisher  # type: ignore[attr-defined]
    return service


def text_content(body: str = "Hi {{name}}", **over) -> dict[str, Any]:
    base = {"body": body, "variables": [{"name": "name"}]}
    base.update(over)
    return base

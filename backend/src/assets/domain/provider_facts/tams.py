"""TAMS provider facts: ``tams.flow/1``, what the store said about a flow.

Allowed at every level (rendition, component, track). A component that is the root flow
itself (muxed, orphan) carries only ``flow_id`` and ``source_id``; the full flow facts sit
on the rendition, so nothing is stored twice.

``medialake_tags`` and ``origin_flow_id`` describe a derived asset's own store Source:
the ``medialake.*`` tags Media Lake wrote on a flow it created, and the origin rendition
that flow mirrors. Store tags (``tags``) never carry a ``medialake.*`` key, so a reader
never mistakes Media Lake's own marks for the store's.

The flow-id pattern here is the only TAMS id pattern in the assets service.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from domain.provider_facts import FactsLevel, ProviderDefinition, ProviderFactsSchema
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

FLOW_SCHEMA = "tams.flow/1"

_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
Uuid = Annotated[str, Field(pattern=_UUID)]
_ISO = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"

MAX_TAGS = 16
MAX_TAG_KEY = 64
MAX_TAG_VALUE = 256
MAX_TAG_LIST = 8
MEDIALAKE_TAG_PREFIX = "medialake."
_MEDIALAKE_TAG_KEY = r"^medialake\.[a-z0-9_.-]{1,55}$"

#: Keys that describe a whole rendition and are refused on a component or a track.
RENDITION_ONLY_KEYS = frozenset(
    {"origin_flow_id", "ladder_video_flow_id", "nested_collector_ids", "collection_member_ids"}
)

TagValue = str | list[str]


def _check_tags(tags: dict[str, TagValue], *, medialake: bool) -> dict[str, TagValue]:
    if len(tags) > MAX_TAGS:
        raise ValueError(f"at most {MAX_TAGS} tags")
    for key, value in tags.items():
        if not key or len(key) > MAX_TAG_KEY:
            raise ValueError(f"tag key {key!r} must be 1-{MAX_TAG_KEY} characters")
        if medialake and not re.match(_MEDIALAKE_TAG_KEY, key):
            raise ValueError(f"tag key {key!r} must match {_MEDIALAKE_TAG_KEY}")
        if not medialake and key.startswith(MEDIALAKE_TAG_PREFIX):
            raise ValueError(f"tag key {key!r} is Media Lake's own; send it in medialake_tags")
        values = value if isinstance(value, list) else [value]
        if isinstance(value, list) and len(value) > MAX_TAG_LIST:
            raise ValueError(f"tag {key!r} holds more than {MAX_TAG_LIST} values")
        if any(len(item) > MAX_TAG_VALUE for item in values):
            raise ValueError(f"tag {key!r} has a value over {MAX_TAG_VALUE} characters")
    return tags


class TamsFlowFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow_id: Uuid
    source_id: Uuid | None = None
    scope: Literal["source", "member", "outside"] | None = None
    format: str | None = Field(default=None, max_length=128, pattern=r"^urn:")
    generation: int | None = Field(default=None, ge=0, le=1000)
    metadata_version: str | None = Field(default=None, max_length=128)
    segments_updated: str | None = Field(default=None, pattern=_ISO)
    metadata_updated: str | None = Field(default=None, pattern=_ISO)
    read_only: bool | None = None
    store_status: str | None = Field(default=None, max_length=64)
    tags: dict[str, TagValue] | None = None
    medialake_tags: dict[str, TagValue] | None = None
    origin_flow_id: Uuid | None = None
    ladder_video_flow_id: Uuid | None = None
    collection_role: str | None = Field(default=None, max_length=64)
    collected_by_flow_id: Uuid | None = None
    depth: int | None = Field(default=None, ge=0, le=3)
    nested_collector_ids: list[Uuid] | None = Field(default=None, max_length=24)
    collection_member_ids: list[Uuid] | None = Field(default=None, max_length=24)

    @field_validator("tags")
    @classmethod
    def _store_tags(cls, value: dict[str, TagValue] | None) -> dict[str, TagValue] | None:
        return None if value is None else _check_tags(value, medialake=False)

    @field_validator("medialake_tags")
    @classmethod
    def _own_tags(cls, value: dict[str, TagValue] | None) -> dict[str, TagValue] | None:
        return None if value is None else _check_tags(value, medialake=True)

    @model_validator(mode="after")
    def _level(self, info: ValidationInfo) -> TamsFlowFacts:
        level = (info.context or {}).get("level")
        if level is not None and level != FactsLevel.RENDITION:
            present = sorted(k for k in RENDITION_ONLY_KEYS if getattr(self, k) is not None)
            if present:
                raise ValueError(f"{', '.join(present)} may be set on a rendition only")
        return self


PROVIDER = ProviderDefinition(
    name="tams",
    schemas=(
        ProviderFactsSchema(
            schema=FLOW_SCHEMA,
            levels=frozenset({FactsLevel.RENDITION, FactsLevel.COMPONENT, FactsLevel.TRACK}),
            model=TamsFlowFacts,
        ),
    ),
    playback="tams_flow",
)

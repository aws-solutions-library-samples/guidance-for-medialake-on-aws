"""Provider facts: what a provider said about a rendition, a component or a track.

A rendition's generic fields (purposes, technical shape, state, timerange) are the same
for every provider. What only one provider knows — a TAMS flow's generation, its tags,
its collection role — rides beside them as ``provider_facts``
``{provider, schema, data}``. This module is the registry that validates those objects.

* **Plug and play.** A provider is one module here (its models, one
  :class:`ProviderFactsSchema` per schema id, one ``PROVIDER``) plus one entry in
  :data:`PROVIDERS`. The route, the core model, the event, the search mapping and the
  UI do not change. A duplicate provider or schema id fails loudly at build time; there
  is no discovery by import side effect.
* **A schema version is immutable.** A changed shape is a new schema id beside the old
  one, so stored rows stay valid.
* **Playback is a registry attribute.** :attr:`ProviderDefinition.playback` names the
  descriptor kind the assets service may build for that provider's playing rendition,
  so no reader tests a provider name.
* **Nothing decides on provider facts.** Search does not index them and resolve does not
  read them; they exist so a person can see what the provider said.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from shared_utilities.models import BaseRequest

#: Compact UTF-8 JSON size cap of one normalised ``data`` object.
MAX_FACTS_BYTES = 2048


class FactsLevel(StrEnum):
    RENDITION = "rendition"
    COMPONENT = "component"
    TRACK = "track"


class ProviderFactsInvalid(ValueError):
    """A provider-facts object the registry refuses (400 ``PROVIDER_FACTS_INVALID``)."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class ProviderFacts(BaseRequest):
    """The stored and wire form of a provider-facts object at any level."""

    provider: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    # Named ``schema_id`` because a field called ``schema`` shadows a BaseModel attribute;
    # the wire and stored key is ``schema``.
    schema_id: str = Field(alias="schema", pattern=r"^[a-z][a-z0-9-]*\.[a-z0-9_-]+/[0-9]{1,3}$")
    data: dict


@dataclass(frozen=True)
class ProviderFactsSchema:
    schema: str
    levels: frozenset[FactsLevel]
    #: ``extra="forbid"``: an unknown key is refused rather than stored unread.
    model: type[BaseModel]


@dataclass(frozen=True)
class ProviderDefinition:
    name: str
    schemas: tuple[ProviderFactsSchema, ...]
    #: The playback descriptor kind the assets service may build for this provider's
    #: renditions, or None: its renditions resolve but play the source URL.
    playback: Literal["tams_flow"] | None = None


def _error_path(exc: ValidationError) -> str:
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(part) for part in first.get("loc", ()))
    msg = first.get("msg", "invalid")
    return f"data.{loc}: {msg}" if loc else msg


class ProviderFactsRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ProviderDefinition] = {}
        self._schemas: dict[tuple[str, str], ProviderFactsSchema] = {}

    def register(self, definition: ProviderDefinition) -> None:
        if definition.name in self._providers:
            raise ValueError(f"provider {definition.name!r} is registered twice")
        seen: set[str] = set()
        for schema in definition.schemas:
            if schema.schema in seen:
                raise ValueError(
                    f"provider {definition.name!r} declares schema {schema.schema!r} twice"
                )
            if not schema.schema.startswith(f"{definition.name}."):
                raise ValueError(
                    f"schema {schema.schema!r} must be named after its provider {definition.name!r}"
                )
            seen.add(schema.schema)
        self._providers[definition.name] = definition
        for schema in definition.schemas:
            self._schemas[(definition.name, schema.schema)] = schema

    def providers(self) -> frozenset[str]:
        return frozenset(self._providers)

    def playback(self, provider: str | None) -> str | None:
        definition = self._providers.get(provider or "")
        return definition.playback if definition else None

    def validate(self, facts: ProviderFacts | dict, level: FactsLevel) -> dict:
        """The normalised stored form ``{provider, schema, data}``; raises :class:`ProviderFactsInvalid`."""
        if not isinstance(facts, ProviderFacts):
            try:
                facts = ProviderFacts.model_validate(facts)
            except ValidationError as exc:
                raise ProviderFactsInvalid(f"provider_facts: {_error_path(exc)}") from exc
        schema = self._schemas.get((facts.provider, facts.schema_id))
        if schema is None:
            raise ProviderFactsInvalid(
                f"provider_facts.schema {facts.schema_id!r} is not registered for provider "
                f"{facts.provider!r}",
                field="schema",
            )
        if level not in schema.levels:
            raise ProviderFactsInvalid(
                f"provider_facts.schema {facts.schema_id!r} is not allowed at the {level} level",
                field="schema",
            )
        try:
            data = schema.model.model_validate(facts.data, context={"level": level}).model_dump(
                mode="json", exclude_none=True
            )
        except ValidationError as exc:
            raise ProviderFactsInvalid(f"provider_facts.{_error_path(exc)}", field="data") from exc
        size = len(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        if size > MAX_FACTS_BYTES:
            raise ProviderFactsInvalid(
                f"provider_facts.data is {size} bytes; at most {MAX_FACTS_BYTES} are stored",
                field="data",
            )
        return {"provider": facts.provider, "schema": facts.schema_id, "data": data}


def _providers() -> tuple[ProviderDefinition, ...]:
    from domain.provider_facts import tams

    return (tams.PROVIDER,)


def build_registry(
    providers: tuple[ProviderDefinition, ...] | None = None,
) -> ProviderFactsRegistry:
    """The registry of every shipped provider (or of ``providers``, for tests)."""
    registry = ProviderFactsRegistry()
    for definition in providers if providers is not None else PROVIDERS:
        registry.register(definition)
    return registry


#: Every shipped provider. A new provider is one module plus one entry here.
PROVIDERS: tuple[ProviderDefinition, ...] = _providers()

#: The shipped registry, built once per process.
REGISTRY: ProviderFactsRegistry = build_registry()

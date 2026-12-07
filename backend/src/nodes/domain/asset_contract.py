"""What a node declares it consumes from, and produces onto, an asset.

Nothing about a node's relationship to asset bytes was declared anywhere before this.
``accepts: ["any"]`` was the whole vocabulary and it gated nothing, so:

* the middleware could not resolve a subject on the node's behalf — every handler
  hand-rolled its own probe over whatever the trigger happened to put on the payload,
  and seven of them ended in a fabricated ``CONTENT_BUCKET`` path;
* a deploy could not tell that a graph's entry node needed an asset the trigger could
  never supply, so the pipeline deployed clean and failed at runtime;
* an authoring UI could not say why a pipeline was not runnable on a given asset.

All three need the same thing: the requirement written down where a machine can read
it. That is this module.

``consumes``
------------
::

    "consumes": {
      "subject": "required",
      "accepts": ["proxy/viewing", "source/original"],
      "components": "primary",
      "constraints": {"maxHeight": 1080}
    }

``produces``
------------
::

    "produces": {
      "target": "new_representation",
      "representation": {"purposes": ["proxy/viewing"], "structure": "single_file"},
      "components": [{"role": "primary", "kind": "video"}]
    }

Purpose and role spellings are validated for SHAPE only. The closed registries live in
the Asset Service (``assets/domain/purposes.py``, ``assets/domain/roles.py``), which is
a different Lambda package with a different layer — importing it here would fail at
runtime quite apart from crossing a domain boundary. Membership is enforced where the
value is used: the resolver refuses an unregistered purpose, and a component write
refuses a slot illegal for its structure.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

__all__ = [
    "ComponentsMode",
    "NodeConsumes",
    "NodeProduces",
    "ProducedComponent",
    "ProducedRepresentation",
    "ProduceTarget",
    "SubjectRequirement",
]

#: ``type/subtype``, or a bare ``type`` standing for every subtype of that type.
#:
#: The TYPE segment admits no underscore, and that is load-bearing rather than
#: cosmetic: every registry type is a single word (``source``, ``master``, ``proxy``,
#: ``stem``, ``still``, ``text``), while every legacy flat name contains one
#: (``viewing_proxy``, ``source_original``, ``audio_stem``, ``web_preview``). Without
#: this, a stale flat name parses cleanly as a bare type wildcard and is accepted here,
#: only to match nothing at resolve time — the exact silent-miss this contract exists
#: to prevent. Subtypes may carry an underscore; nothing depends on them not to.
_PURPOSE_RE = re.compile(r"^[a-z]+(?:/[a-z][a-z0-9_]*)?$")
#: ``<slot>[.<discriminator>]``.
_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[A-Za-z0-9][A-Za-z0-9_-]*)?$")


class SubjectRequirement(StrEnum):
    """Whether the node needs the run's subject asset."""

    #: The node cannot run without one. A deploy fails when no trigger can supply it.
    REQUIRED = "required"
    #: The node uses it when present (e.g. behind an explicit ``sourceUri`` override).
    OPTIONAL = "optional"
    #: The node never touches asset bytes.
    NONE = "none"


class ComponentsMode(StrEnum):
    """How much of the resolved representation the node needs."""

    #: The entry-point component — the manifest, the index, or the sole file.
    PRIMARY = "primary"
    #: Every component, for a node that processes a package track by track.
    ALL = "all"


class ProduceTarget(StrEnum):
    """Where the node's output lands."""

    #: A brand-new representation on the subject asset.
    NEW_REPRESENTATION = "new_representation"
    #: A component added to (or replacing one in) an existing representation.
    EXISTING_REPRESENTATION = "existing_representation"


def _validate_purposes(values: list[str]) -> list[str]:
    for value in values:
        if not _PURPOSE_RE.fullmatch(value):
            raise ValueError(
                f"purpose {value!r} must be spelled 'type/subtype' (or a bare 'type' "
                "standing for all of its subtypes), lowercase"
            )
    return values


class NodeConsumes(BaseModel):
    """What the node needs from the run's subject asset."""

    subject: SubjectRequirement = SubjectRequirement.NONE
    #: ORDERED preference list. Earlier entries win; the resolver reports which one
    #: matched. This is not a fallback chain — nothing fails and gets retried, the
    #: whole order travels in one request.
    accepts: list[str] = Field(default_factory=list)
    components: ComponentsMode = ComponentsMode.PRIMARY
    constraints: dict[str, Any] = Field(default_factory=dict)
    #: Read the source version the run was started for. Absent
    #: (the default) means pinned; ``false`` only for a node that must see the newest
    #: bytes whatever triggered the run. ``None`` rather than ``True`` so the stored
    #: contract of every existing node is unchanged.
    pin: bool | None = None

    @model_serializer(mode="wrap")
    def _omit_default_pin(self, handler):
        """Store ``pin`` only when a node opts out, so existing contracts are unchanged."""
        data = handler(self)
        if isinstance(data, dict) and data.get("pin") is None:
            data.pop("pin", None)
        return data

    @field_validator("accepts")
    @classmethod
    def _accepts_shape(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("accepts must not repeat a purpose")
        return _validate_purposes(value)

    @model_validator(mode="after")
    def _a_needed_subject_needs_purposes(self) -> NodeConsumes:
        """A node that needs a subject must say which representations it will take.

        Without this, "needs an asset" is unactionable: the middleware has nothing to
        resolve against and a deploy-time check has nothing to verify. Defaulting to
        some purpose would silently pick one the author never chose, and the node would
        then process the wrong representation successfully.
        """
        if self.subject is not SubjectRequirement.NONE and not self.accepts:
            raise ValueError(
                f"consumes.subject is {self.subject.value!r} but consumes.accepts is "
                "empty; name the purposes this node will take, most preferred first"
            )
        if self.subject is SubjectRequirement.NONE and self.accepts:
            raise ValueError(
                "consumes.accepts is set but consumes.subject is 'none'; either "
                "declare the subject requirement or drop the accepts list"
            )
        return self


class ProducedRepresentation(BaseModel):
    """The representation a producing node registers."""

    purposes: list[str] = Field(min_length=1)
    structure: str = "single_file"

    @field_validator("purposes")
    @classmethod
    def _purposes_shape(cls, value: list[str]) -> list[str]:
        for purpose in value:
            if "/" not in purpose:
                raise ValueError(
                    f"produced purpose {purpose!r} must name an exact 'type/subtype'; "
                    "a bare type is a wildcard, which is meaningless when writing"
                )
        return _validate_purposes(value)


class ProducedComponent(BaseModel):
    """One component slot the node writes.

    ``role`` is the identity: a component id derives from
    ``(representation_id, role)``, so declaring the role is what makes a re-run an
    upsert rather than a duplicate.
    """

    role: str
    kind: str = ""
    #: Whether the node can supply a content hash. It is not required for identity —
    #: only for the no-op optimisation on an unchanged re-write.
    provides_content_hash: bool = False

    @field_validator("role")
    @classmethod
    def _role_shape(cls, value: str) -> str:
        if not _ROLE_RE.fullmatch(value):
            raise ValueError(
                f"role {value!r} must be '<slot>[.<discriminator>]' — a lowercase slot, "
                "optionally one alphanumeric discriminator token"
            )
        return value


class NodeProduces(BaseModel):
    """What the node writes back onto the asset."""

    target: ProduceTarget = ProduceTarget.NEW_REPRESENTATION
    representation: ProducedRepresentation | None = None
    components: list[ProducedComponent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _declaration_is_complete(self) -> NodeProduces:
        if self.target is ProduceTarget.NEW_REPRESENTATION and self.representation is None:
            raise ValueError(
                "produces.target is 'new_representation' but produces.representation "
                "is absent; name the purposes and structure being registered"
            )
        if not self.components:
            raise ValueError(
                "produces declares no components; a representation with no essence is "
                "unreachable bytes rather than a valid state"
            )
        roles = [component.role for component in self.components]
        duplicates = sorted({role for role in roles if roles.count(role) > 1})
        if duplicates:
            raise ValueError(
                f"produces declares the same role twice: {', '.join(duplicates)} — a "
                "role is a slot, and a slot holds one component"
            )
        return self

"""The Space manifest: ``extensions/spaces/<id>/<version>/space-manifest.json``.

One strict source model for the ``space`` extension family. Its generated JSON Schema
(``extensions/spaces/space-manifest.schema.json``, written by ``make gen-schemas``) is
what the frontend sync step validates against, so the model is the single source of
truth for the manifest shape.

Pure Python + pydantic; no AWS.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from .models import SourceManifestModel

__all__ = [
    "ACCENTS",
    "RESERVED_SPACE_IDS",
    "SPACE_ENTRY_PATH",
    "SPACE_ID_MAX_LENGTH",
    "SPACE_ID_MIN_LENGTH",
    "SPACE_ID_PATTERN",
    "SPACE_ID_RE",
    "SPACE_ID_SHAPE_PATTERN",
    "SPACE_ID_SHAPE_RE",
    "SpaceHandle",
    "SpaceManifest",
]

#: A Space id: lowercase letters, digits and single hyphens, starting with a letter.
#: No dot (a dot would let an id name a sub-resource of ``spaces``), no slash, no
#: uppercase, no percent sign.
#: The one source of the id length bounds: the model, the permission-set validator and (through
#: a test that reads this file) the frontend entry check all use them.
SPACE_ID_MIN_LENGTH = 2
SPACE_ID_MAX_LENGTH = 32
#: The shape alone. Per-user items may be stored under a reserved id, so the Me service checks
#: this one; every place that names a customer Space checks ``SPACE_ID_PATTERN``.
SPACE_ID_SHAPE_PATTERN = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
SPACE_ID_SHAPE_RE = re.compile(SPACE_ID_SHAPE_PATTERN)
#: The shell keeps the last-used Space under this id in the preference table. A Space with this
#: id would share the shell's items, so no Space may have it. The negative lookahead below is the
#: same text in the model, the generated schema and ``spaceAccess.ts``; keep the three in step.
RESERVED_SPACE_IDS = ("shell",)
SPACE_ID_PATTERN = r"^(?!shell$)[a-z][a-z0-9]*(-[a-z0-9]+)*$"
SPACE_ID_RE = re.compile(SPACE_ID_PATTERN)

#: The eight tile colours (theme tokens, set once for light and once for dark).
ACCENTS = ("teal", "amber", "violet", "rose", "coral", "blue", "green", "slate")

#: shortcut: the registry's ``import.meta.glob`` is fixed at ``src/index.tsx``; widen the
#: glob in ``frontend/src/features/spaces/registry.ts`` and this pattern together.
SPACE_ENTRY_PATH = "src/index.tsx"

#: A permission string in the existing grammar, by shape only. The extension lint's
#: scope gate checks the resource and action against the catalog.
_SCOPE_PATTERN = r"^[a-z*][a-z0-9.*-]*:[a-z_*]+$"
Scope = Annotated[str, StringConstraints(pattern=_SCOPE_PATTERN, max_length=120)]
_SEMVER_PATTERN = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$"


class SpaceHandle(SourceManifestModel):
    """A resource kind the Space can open, and the Space route that shows it."""

    kind: Literal["asset", "collection", "entity"]
    route: str = Field(min_length=1, max_length=200, pattern=r"^/[A-Za-z0-9/_$.-]*$")


class SpaceManifest(SourceManifestModel):
    # The model checks the shape with the default engine (its ``$`` refuses a trailing newline)
    # and the reserved ids in ``_not_reserved``. The generated schema carries the full pattern
    # with its lookahead, which is what the Node sync check and ``isValidSpaceId`` run.
    id: str = Field(
        min_length=SPACE_ID_MIN_LENGTH,
        max_length=SPACE_ID_MAX_LENGTH,
        pattern=SPACE_ID_SHAPE_PATTERN,
        json_schema_extra={"pattern": SPACE_ID_PATTERN},
    )
    name: str = Field(min_length=1, max_length=60)
    icon: str = Field(min_length=1, max_length=64)
    #: A label for the launcher tile, at most 200 characters (the extension contract).
    description: str = Field(max_length=200)
    version: str = Field(pattern=_SEMVER_PATTERN)
    entry: str = Field(pattern=r"^src/index\.tsx$")
    scopes: list[Scope] = Field(default_factory=list, max_length=64)
    handles: list[SpaceHandle] = Field(default_factory=list, max_length=16)
    # Strict: a manifest is JSON, and ``"yes"`` is not a boolean (the sync step's schema check
    # says so too).
    example: bool = Field(default=False, strict=True)
    accent: Literal["teal", "amber", "violet", "rose", "coral", "blue", "green", "slate"]
    tagline: str = Field(max_length=40)

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_SPACE_IDS:
            raise ValueError(f"{value!r} is a reserved Space id")
        return value

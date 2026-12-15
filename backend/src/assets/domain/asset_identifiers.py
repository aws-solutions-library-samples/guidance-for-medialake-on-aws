"""Asset identifiers — how other systems name an asset.

An edit decision list names its sources by clip name, file name or reel; an OMC payload by
``identifier[]``; a camera report by roll. None of those is the asset's id, and a lookup
that went through search would answer from a projection that filters only profile-exposed
fields and lags writes. So identifiers are their own rows (``infra/keys.py``), written by
registration for the two every original has and by ``PUT /assets/{id}/identifiers`` for
the rest, and read back exactly by ``POST /assets/identifiers/lookup``.

Values compare NORMALISED — trimmed and case-folded — because the same reel is ``A001``
on a slate and ``a001`` in an EDL; the value as written is kept beside it. Scopes are the
caller's vocabulary under a closed spelling, so one identifier's scope can never run into
its value inside a key.

Pure: no AWS. The repository stores, the routes validate through the models below.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest

__all__ = [
    "CLIP_NAME",
    "FILENAME",
    "MAX_IDENTIFIER_LENGTH",
    "MAX_LOOKUP_VALUES",
    "MAX_VALUES_PER_SCOPE",
    "LookupIdentifiersRequest",
    "PutIdentifiersRequest",
    "clip_name_of",
    "normalise",
    "registration_identifiers",
    "validate_scope",
]

#: The two scopes registration writes for every original: the file's basename and the
#: basename without its extension (what a camera, an NLE and an EDL call the clip).
FILENAME = "filename"
CLIP_NAME = "clip-name"

#: One lookup answers at most this many values — an EDL's distinct sources in one call.
MAX_LOOKUP_VALUES = 500

#: A scope holds a handful of values per asset (a clip on two tapes); more is a misuse.
MAX_VALUES_PER_SCOPE = 20

#: Kept well inside DynamoDB's 2 KB partition-key limit with the tenant and scope added.
MAX_IDENTIFIER_LENGTH = 512

#: A scope is a lowercase token: ``reel``, ``tape``, ``umid``, ``clip-name``, an OMC
#: ``identifierScope`` such as ``labkoat``. No ``#``, so a key can always be split back.
_SCOPE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")


def validate_scope(scope: str) -> str:
    """The scope, or ``ValueError`` when it is not a lowercase token."""
    if not isinstance(scope, str) or not _SCOPE.match(scope):
        raise ValueError(
            f"identifier scope {scope!r} must be a lowercase token of letters, digits, '.', "
            "'_' or '-' (at most 63 characters)"
        )
    return scope


def normalise(value: str) -> str:
    """The comparable form of an identifier value: trimmed, case-folded, inner runs of
    whitespace collapsed. Raises ``ValueError`` for an empty or over-long value."""
    text = " ".join(str(value).split()).casefold()
    if not text:
        raise ValueError("an identifier value cannot be empty")
    if len(text) > MAX_IDENTIFIER_LENGTH:
        raise ValueError(f"an identifier value is at most {MAX_IDENTIFIER_LENGTH} characters")
    return text


def clip_name_of(filename: str) -> str | None:
    """A file's clip name: its basename without the last extension (``A001C003.mov`` →
    ``A001C003``). ``None`` when nothing would be left."""
    stem = PurePosixPath(filename).stem.strip()
    return stem or None


def registration_identifiers(storage_uri: str) -> dict[str, str]:
    """The identifiers an original is registered with, from its storage URI's basename."""
    basename = storage_uri.rstrip("/").rsplit("/", 1)[-1].strip()
    if not basename:
        return {}
    identifiers = {FILENAME: basename}
    clip_name = clip_name_of(basename)
    if clip_name:
        identifiers[CLIP_NAME] = clip_name
    # A basename too long to be a key is not an identifier anyone looks up by.
    return {
        scope: value for scope, value in identifiers.items() if len(value) <= MAX_IDENTIFIER_LENGTH
    }


class PutIdentifiersRequest(BaseRequest):
    """``PUT /assets/{id}/identifiers`` — replace the values of each scope named.

    ``{"identifiers": {"reel": ["A001"], "tape": []}}``: ``reel`` becomes exactly
    ``A001``, ``tape`` is cleared, every scope not named is left as it is.
    """

    identifiers: dict[str, list[str]] = Field(min_length=1, max_length=20)

    @field_validator("identifiers")
    @classmethod
    def _check(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        checked: dict[str, list[str]] = {}
        for scope, values in value.items():
            validate_scope(scope)
            if len(values) > MAX_VALUES_PER_SCOPE:
                raise ValueError(
                    f"scope {scope!r} carries {len(values)} values; at most "
                    f"{MAX_VALUES_PER_SCOPE} are allowed"
                )
            kept: dict[str, str] = {}
            for raw in values:
                kept.setdefault(normalise(raw), " ".join(str(raw).split()))
            checked[scope] = list(kept.values())
        return checked


class LookupIdentifiersRequest(BaseRequest):
    """``POST /assets/identifiers/lookup`` — which live assets carry these values of one
    scope. Values are matched normalised; duplicates are answered once."""

    scope: str
    values: list[str] = Field(min_length=1, max_length=MAX_LOOKUP_VALUES)

    @field_validator("scope")
    @classmethod
    def _check_scope(cls, value: str) -> str:
        return validate_scope(value)

    @field_validator("values")
    @classmethod
    def _check_values(cls, value: list[str]) -> list[str]:
        for raw in value:
            normalise(raw)
        return value

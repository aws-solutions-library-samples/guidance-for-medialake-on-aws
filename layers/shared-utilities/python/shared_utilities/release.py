"""The release record — one schema for every versioned extension artifact.

Every version directory under ``extensions/`` carries a ``release.yaml``::

    api_version: medialake.release/v1
    released_at: 2026-09-06          # YYYY-MM-DD — a date, not an instant
    date_source: authored            # authored | git-backfill
    change_kind: dependency-bump     # feature | fix | dependency-bump | breaking
    breaking: false                  # == (change_kind == breaking)
    supersedes: 1.5.0                # optional; the previous version
    source_commit_sha: 3777fccb0     # optional; CI fills on merge
    notes: |
      What changed, for a reader.

Why a sidecar rather than a field on the manifest: the five families do not
share a manifest format (YAML templates, JSON nodes, YAML connector
``template.yaml``, JSON ``agent-manifest.json``). One sidecar gives one schema and
one parser. It also separates the release record from the released thing — the
manifest is content, the record is history, and they have different lifecycles.

Why a date and not a timestamp: a release happened on a day. Every digit after
the day in a deploy-time ``datetime.now()`` is invention. Widening to an ISO
instant happens only at the API boundary (``T00:00:00Z``).

Why ``change_kind`` is tied to semver (:func:`expected_change_kind`): node
version *ranges* (``~1.2.0``) are only trustworthy if a patch really is a patch.
G9 refuses a record whose kind disagrees with the version delta, and that is the
gate that makes automatic patch adoption safe.

Pure Python + pydantic. No AWS, no yaml import at module level — the lint script
and the synth path load YAML themselves and hand this module a dict.

"""

from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from typing import Any, Literal, NamedTuple

from pydantic import Field, ValidationError, field_validator, model_validator

from .models import SourceManifestModel

__all__ = [
    "API_VERSION",
    "ChangeKind",
    "DateSource",
    "ReleaseRecord",
    "ReleaseRecordError",
    "SemVer",
    "expected_change_kind",
    "parse_release_record",
    "parse_semver",
]

API_VERSION = "medialake.release/v1"

_SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


class ChangeKind(StrEnum):
    """What kind of change a release is. Must agree with the semver delta (G9)."""

    FEATURE = "feature"
    FIX = "fix"
    DEPENDENCY_BUMP = "dependency-bump"
    BREAKING = "breaking"


class DateSource(StrEnum):
    """Where ``released_at`` came from.

    ``authored`` is the only value new releases may carry. ``git-backfill`` marks
    the one-time historical backfill (first-commit date of the version directory
    on ``main``) so nobody trusts those dates more than they deserve.
    """

    AUTHORED = "authored"
    GIT_BACKFILL = "git-backfill"


class SemVer(NamedTuple):
    major: int
    minor: int
    patch: int
    prerelease: str | None = None


def parse_semver(text: str) -> SemVer:
    """Parse ``MAJOR.MINOR.PATCH[-pre][+build]``; raise ``ValueError`` otherwise."""
    m = _SEMVER_RE.match(text.strip())
    if not m:
        raise ValueError(f"not a semantic version: {text!r}")
    return SemVer(int(m["major"]), int(m["minor"]), int(m["patch"]), m["pre"])


def expected_change_kind(previous: str, current: str) -> set[ChangeKind]:
    """The ``change_kind`` values a version delta permits (G9).

    - major bump  → ``breaking``
    - minor bump  → ``feature``
    - patch bump  → ``fix`` or ``dependency-bump``

    A first release (no ``previous``) is not checked; call sites skip it.
    """
    prev, cur = parse_semver(previous), parse_semver(current)
    if cur[:3] <= prev[:3]:
        raise ValueError(f"version {current} does not follow {previous}")
    if cur.major != prev.major:
        return {ChangeKind.BREAKING}
    if cur.minor != prev.minor:
        return {ChangeKind.FEATURE}
    return {ChangeKind.FIX, ChangeKind.DEPENDENCY_BUMP}


class ReleaseRecord(SourceManifestModel):
    """The contents of one ``release.yaml``.

    Immutable once published: corrections are made in a later version's notes,
    never by editing history. Immutability is enforced downstream by the
    write-once conditions on the release rows; here the record is just parsed
    strictly.
    """

    api_version: Literal["medialake.release/v1"] = API_VERSION
    released_at: date
    date_source: DateSource = DateSource.AUTHORED
    change_kind: ChangeKind
    breaking: bool = False
    supersedes: str | None = None
    source_commit_sha: str | None = None
    #: Templates only. Why this release deliberately stays behind a newer node
    #: minor. Absent on every other family.
    pin_reason: str | None = Field(default=None, min_length=10, max_length=1000)
    notes: str = Field(min_length=1)

    @field_validator("released_at", mode="before")
    @classmethod
    def _date_only(cls, v: Any) -> Any:
        # yaml.safe_load already yields ``date`` for an unquoted YYYY-MM-DD. A
        # quoted string is accepted only in exactly that shape; a datetime is
        # refused because it implies precision the record does not have.
        if isinstance(v, date) and type(v) is date:
            return v
        if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            return date.fromisoformat(v)
        raise ValueError("released_at must be a YYYY-MM-DD date (not a timestamp)")

    @field_validator("supersedes")
    @classmethod
    def _supersedes_is_semver(cls, v: str | None) -> str | None:
        if v is not None:
            parse_semver(v)
        return v

    @field_validator("source_commit_sha")
    @classmethod
    def _sha_shape(cls, v: str | None) -> str | None:
        if v is not None and not _SHA_RE.fullmatch(v):
            raise ValueError("source_commit_sha must be a 7-40 char lowercase hex sha")
        return v

    @field_validator("notes")
    @classmethod
    def _notes_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("notes must not be blank")
        return v

    @model_validator(mode="after")
    def _breaking_agrees_with_kind(self) -> ReleaseRecord:
        is_breaking = self.change_kind is ChangeKind.BREAKING
        if self.breaking != is_breaking:
            raise ValueError(
                f"breaking={self.breaking!r} disagrees with "
                f"change_kind={self.change_kind.value!r}; "
                "set breaking: true iff change_kind is breaking"
            )
        return self

    def released_at_instant(self) -> str:
        """The API-boundary widening: ``YYYY-MM-DDT00:00:00Z``."""
        return f"{self.released_at.isoformat()}T00:00:00Z"


class ReleaseRecordError(ValueError):
    """A ``release.yaml`` failed to parse. ``path`` names the file."""

    def __init__(self, path: str, detail: str) -> None:
        self.path = path
        self.detail = detail
        super().__init__(f"{path}: {detail}")


def parse_release_record(data: Any, *, path: str = "release.yaml") -> ReleaseRecord:
    """Validate an already-loaded ``release.yaml`` mapping, naming the file on error."""
    if not isinstance(data, dict):
        raise ReleaseRecordError(path, "top level must be a mapping")
    try:
        return ReleaseRecord.model_validate(data)
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or "<root>"
            if err["type"] == "extra_forbidden":
                lines.append(f"unknown key {loc!r}")
            else:
                lines.append(f"{loc}: {err['msg']}")
        raise ReleaseRecordError(path, "; ".join(lines)) from exc

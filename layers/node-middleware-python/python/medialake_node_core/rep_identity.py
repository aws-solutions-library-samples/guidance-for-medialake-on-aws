"""Deterministic representation ids, addressed by (asset, role).

WHY THIS EXISTS

A representation id is minted by the PRODUCER, because the producer has to know it
before writing bytes — the managed key is
``.../representations/{rep_id}/{content_segment}/{filename}`` (see ``content_segment``;
historically a hardcoded ``v1``). Several audio nodes minted
``f"rep-{uuid.uuid4().hex[:8]}"``, a fresh value on every run, so re-running a pipeline
did not update a representation, it created another one. Measured on one 2-minute asset
after ~20 runs: 21 ``audio_analysis_master`` representations, 15 each of the four stems,
262 representation rows in total, and 1.22 GB of byte-identical duplicates out of 1.86 GB.
Nothing was at version 2, because nothing was ever recognised as the same thing twice.

``register_representation`` already accepts a client-supplied id precisely for this — its
own comment calls it "idempotency + identity-addressed producers" — and
``version_service.supersede_representation`` bumps an existing one to v+1. Neither is
reachable without a STABLE id, which is what this module provides.

THE IDENTITY RULE, AND WHAT IT DELIBERATELY DOES NOT INCLUDE

The id is a function of ``(tenant, asset, role)`` and nothing else. "The analysis master
for this asset" is one representation for the asset's whole life; re-rendering it at a
different sample rate produces a new VERSION of that representation, not a second one.

Encoding the render parameters in the identity was the alternative and it is a different
product decision: it would make a 48 kHz master a separate representation sitting beside
the 44.1 kHz one, so a consumer asking for "the analysis master" would find two and have
to choose. Versioning answers "what is current" on its own, which is the question callers
actually ask.

ROLE TOKENS ARE NOT PURPOSE STRINGS

Roles are spelled independently of the purpose vocabulary on purpose. Purposes have
already been re-spelled once (flat ``stem_vocals`` to registry ``stem/audio`` — the
registry declares one stem subtype, so the stem name survives only in the role), and had
the id been derived from the purpose, that rename would silently have re-addressed every
representation — one final duplicate of everything, on the release that was meant to tidy
the naming up. A role token is an internal, stable handle; the purpose is the external,
governed label. They are allowed to move independently.
"""

from __future__ import annotations

import hashlib
from typing import Final

#: Width in hex characters, matching the incumbent ``rep-{uuid4hex[:8]}`` shape so ids
#: stay visually and structurally interchangeable with the ones already in the table.
_WIDTH: Final = 8

#: Role tokens in use. Named as constants rather than passed as free strings so a typo is
#: an ImportError at deploy rather than a silently different id — which would present as
#: "a duplicate representation appeared again" long after the change that caused it.
ROLE_AUDIO_ANALYSIS_MASTER: Final = "audio:analysis-master"
ROLE_AUDIO_ASR_DERIVATIVE: Final = "audio:asr-derivative"


#: Width in hex characters of a content-addressed key segment. 64 bits. Two DIFFERENT
#: renders of one representation would have to collide to overwrite each other, and a
#: representation accumulates versions at human speed — a handful, not millions — so the
#: birthday bound here is ~1e-16 rather than anything worth defending against. Wider would
#: only make keys harder to read in a console.
_CONTENT_WIDTH: Final = 16

#: Segment used when the producer reports no content hash. The literal the whole estate
#: already writes, so a producer that cannot hash keeps its current keys exactly.
_UNVERSIONED_SEGMENT: Final = "v1"


def content_segment(content_hash: str | None, *, algorithm: str = "sha256") -> str:
    """The key segment under which one render's bytes live, e.g. ``sha256-3f9a2b1c8d4e6f70``.

    WHY NOT ``v{n}``

    The incumbent layout hardcodes ``/v1/``, and every producer writes that same literal —
    so a re-render lands on the object the previous render wrote. That is survivable while
    nothing versions, and fatal as soon as something does: a version record for v1 would
    describe bytes that v2 had already overwritten, and ``GET
    /representations/{id}/versions/1`` would resolve to a location holding v2's content. The
    restore path would hand back the wrong audio while reporting success.

    Writing ``/v{n}/`` instead was the obvious alternative and it is worse than it looks. A
    producer cannot know ``n`` without reading the catalog first, and between that read and
    its write another run can read the same ``n`` — so two renders both write ``/v4/`` and
    one is lost, silently, with both version records naming the same key. Content-addressing
    needs no read: the same bytes always land on the same key, and different bytes never
    collide, so the write is idempotent by construction and every version's bytes survive
    without anyone coordinating.

    The algorithm is named in the segment because it is what makes the digest meaningful —
    an unlabelled hex run invites the assumption it is a SHA-256 when it might be the
    CRC64NVME that S3 reports. Callers pass what they actually computed.

    Returns ``"v1"`` when there is no hash. A producer that cannot hash its output keeps
    the exact keys it writes today rather than being pushed onto a second layout: such a
    representation cannot be versioned anyway, because without a hash there is no way to
    tell a re-render from a re-registration.
    """
    if not content_hash:
        return _UNVERSIONED_SEGMENT
    label = (algorithm or "").strip().lower() or "hash"
    return f"{label}-{content_hash[:_CONTENT_WIDTH]}"


def stem_role(stem_name: str, region_index: int = 0) -> str:
    """The role token for one separated stem, e.g. ``stem:vocals:r0``.

    THE REGION INDEX IS PART OF THE IDENTITY, NOT DECORATION. A multi-region separation
    emits one vocal stem per detected music region, and they are different audio. Keying
    on the stem name alone would have region 1's vocals overwrite region 0's under a
    representation whose technical metadata described the first — which is exactly the
    hazard the incumbent ``uuid4`` comment warned about, and the half of it that a stable
    id must still respect.

    Lower-cased and stripped so ``Vocals`` and ``vocals`` address the same
    representation. A separator that renames its tracks changes identity, which is
    correct: a differently-named track is a different thing, not a new version.
    """
    index = int(region_index)
    if index < 0:
        raise ValueError(f"region_index must be >= 0, got {region_index!r}")
    return f"stem:{stem_name.strip().lower()}:r{index}"


def role_representation_id(tenant_id: str, asset_id: str, role: str) -> str:
    """A stable ``rep-xxxxxxxx`` for one (tenant, asset, role).

    SHA-256 over NUL-separated fields rather than a concatenation: without a separator
    that cannot appear in any of them, ``("a", "bc")`` and ``("ab", "c")`` hash alike, and
    an asset id ending in a role-like suffix could collide with another asset's role.

    Truncated to 8 hex characters. That is 32 bits, so a birthday collision needs ~77,000
    roles — and the space is scoped to ONE asset, which has tens of representations at
    most. The truncation is about matching the existing id shape, not about entropy
    budget, and a collision would be between two roles of the same asset rather than
    across the estate.
    """
    if not tenant_id or not asset_id or not role:
        raise ValueError(
            "role_representation_id needs a non-empty tenant, asset and role: an id "
            f"derived from a blank field is not identity-addressed. Got "
            f"tenant={tenant_id!r} asset={asset_id!r} role={role!r}"
        )
    digest = hashlib.sha256(
        b"\x00".join((tenant_id.encode(), asset_id.encode(), role.encode()))
    ).hexdigest()
    return f"rep-{digest[:_WIDTH]}"

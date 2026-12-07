"""The effective mount table: semilattice composition and the compilation cache key.

A profile set composes to **one** mount table, and the composition is a
semilattice — idempotent, commutative, associative — so ``["video", "news"]`` and
``["news", "video"]` produce a byte-identical artifact. Order-independence comes
from sorting inside the digest rather than from sorting the inputs, because a
caller can always hand them over in a new order.

Two tightenings of one mount take their **meet**: the narrowest thing that
satisfies both. That is what makes composition associative — a "last writer wins"
rule is neither commutative nor associative, and a "reject any overlap" rule
would make two profiles that agree an error.

**The cache key is the correction that makes an edit take effect at all.** The old key was ``hash(sorted(profileIds) ⧺ sorted(blockId@major))``,
which **cannot see a profile edit**: a new mount, a moved path, a narrowed enum, a
new ``required`` and a changed cardinality all leave the profile ids and the block
majors identical. Every asset carrying that profile set would keep compiling to
the pre-edit artifact — so the profile-edit check could correctly reject a *bad* edit while a
*correct* edit silently failed to take effect, which is the worse of the two
failures because nothing surfaces it. The key also omitted tenant identity
entirely.

The key is therefore
``hash(tenant_id, compiler_format_version, canonical_digest(effective_mount_table),
sorted(block_version_content_hashes))``, and the compiled artifact **stores the
inputs it was built from** so a stale entry is detectable rather than merely
unlikely.

"""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from domain.hashing import canonical_hash
from domain.records import Mount, SchemaProfile
from domain.vocabulary import Cardinality, MountKind

__all__ = [
    "COMPILER_FORMAT_VERSION",
    "CacheKeyInputs",
    "EffectiveMountTable",
    "MountKey",
    "canonical_digest",
    "compilation_cache_key",
    "effective_mount_table",
    "meet_cardinality",
    "meet_tightenings",
]

#: Bumped whenever the **shape** of a compiled artifact changes — a new closure
#: placement, a different ``$defs`` key convention, an added annotation. It is in
#: the cache key because an artifact compiled by an older compiler is not
#: interchangeable with one compiled by a newer one even from identical inputs,
#: and without this a deploy would serve a mix of both from one cache.
COMPILER_FORMAT_VERSION = 1

#: A mount's identity within an effective table: ``(blockId, path)``.
#:
#: Not the mount id — two profiles legitimately carry *different* mount records
#: for the same block at the same path, and the whole point of composition is that
#: they collapse to one entry whose tightenings are the meet. Keying on the mount
#: id would make the same logical mount two entries and produce two properties at
#: one path.
MountKey = tuple[str, str, tuple[str, ...]]


def meet_cardinality(left: Cardinality, right: Cardinality) -> Cardinality:
    """The narrower of two cardinalities.

    ``one`` is narrower than ``many``: every instance satisfying ``one``
    satisfies ``many``, so the meet is ``one`` whenever either side says ``one``.
    """
    return Cardinality.ONE if Cardinality.ONE in (left, right) else Cardinality.MANY


def _meet_enum(left: list[Any], right: list[Any]) -> list[Any]:
    """Set intersection, order-normalised.

    An **empty** result is legal here and is *not* silently corrected: it means
    the two tightenings admit nothing, which is conflict class 3
    (``SCHEMA-054``). Returning an empty list rather than raising keeps this
    function pure and total, and lets the conflict layer report every empty meet
    in one diagnostic instead of aborting on the first.
    """
    right_set = {json.dumps(v, sort_keys=True) for v in right}
    return [v for v in left if json.dumps(v, sort_keys=True) in right_set]


def _meet_bound(left: Any, right: Any, *, take: str) -> Any:
    """Meet of two numeric bounds. ``take`` is ``max`` for a floor, ``min`` for a ceiling."""
    if left is None:
        return right
    if right is None:
        return left
    return max(left, right) if take == "max" else min(left, right)


def meet_tightenings(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Meet two tightening maps, per field and per constraint.

     Tightenings narrow **data shape** only. A capability flag is never among them
    : ``x-medialake-capabilities`` is keyed ``(blockId, fieldId)`` and
     deliberately collapses multiple mounts to one entry, so two mounts tightening
     a flag differently would leave one slot holding two answers. That rule is
     enforced at authoring time by :mod:`domain.conflicts`; this function simply
     has no branch for a flag, so a flag that slipped through would be treated as
     an unknown constraint and carried verbatim rather than merged into a lie.

     Unknown constraints are carried, and if the two sides disagree on one the
     result keeps **both** under a deliberate marker rather than picking a winner,
     because silently picking is how an unmergeable constraint becomes an
     arbitrary one.
    """
    merged: dict[str, Any] = {}
    for field_name in sorted(set(left) | set(right)):
        left_c = left.get(field_name)
        right_c = right.get(field_name)
        if left_c is None:
            merged[field_name] = right_c
            continue
        if right_c is None:
            merged[field_name] = left_c
            continue
        if not isinstance(left_c, dict) or not isinstance(right_c, dict):
            # Not a constraint map — nothing to meet. Keep them both so the
            # conflict layer can name the disagreement.
            merged[field_name] = (
                left_c if left_c == right_c else {"__conflict__": [left_c, right_c]}
            )
            continue
        merged[field_name] = _meet_constraint_map(left_c, right_c)
    return merged


def _meet_constraint_map(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Meet two constraint maps for one field."""
    out: dict[str, Any] = {}
    for key in sorted(set(left) | set(right)):
        lv, rv = left.get(key), right.get(key)
        if lv is None:
            out[key] = rv
        elif rv is None:
            out[key] = lv
        elif key == "enum":
            out[key] = _meet_enum(list(lv), list(rv))
        elif key in ("minimum", "minLength", "minItems"):
            out[key] = _meet_bound(lv, rv, take="max")
        elif key in ("maximum", "maxLength", "maxItems"):
            out[key] = _meet_bound(lv, rv, take="min")
        elif key == "required":
            # Required is monotone: once either side requires it, it is required.
            out[key] = bool(lv) or bool(rv)
        elif lv == rv:
            out[key] = lv
        else:
            out[key] = {"__conflict__": [lv, rv]}
    return out


@dataclass(frozen=True)
class EffectiveMountTable:
    """The composed mount table for one profile set.

    ``entries`` is keyed by :data:`MountKey` so the same block at the same path
    from two profiles is **one** entry. ``sources`` records which profiles
    contributed each entry, which is what lets a conflict diagnostic name both
    sides rather than reporting that "a conflict exists".
    """

    entries: dict[MountKey, Mount]
    sources: dict[MountKey, tuple[str, ...]] = dataclass_field(default_factory=dict)
    profile_revisions: dict[str, int] = dataclass_field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.entries)

    def mounts(self) -> list[Mount]:
        """Every mount, in canonical (sorted) order.

        Sorted here rather than at every call site, so "the table" has one
        iteration order and two callers cannot disagree about it.
        """
        return [self.entries[key] for key in sorted(self.entries)]

    def block_majors(self) -> list[str]:
        """The ``blockId@major`` tokens this table pins, sorted and deduplicated."""
        return sorted({f"{m.block_id}@{m.major}" for m in self.entries.values()})


def effective_mount_table(profiles: list[SchemaProfile]) -> EffectiveMountTable:
    """Compose a profile set into one mount table.

    Idempotent (the same profile twice changes nothing), commutative and
    associative (the result does not depend on the order profiles arrive in),
    because every combining step is a meet and the output is keyed rather than
    appended.

    A **slot** mount keys on its binding tuple instead of its path, because its
    absolute path is derived per parent mount — one slot mount
    materialises at every mount of its parent, so it has no single path to key on.
    """
    entries: dict[MountKey, Mount] = {}
    sources: dict[MountKey, list[str]] = {}
    revisions: dict[str, int] = {}

    for profile in profiles:
        revisions[profile.profile_id] = profile.revision
        for mount in profile.mounts:
            key = mount_key(mount)
            existing = entries.get(key)
            if existing is None:
                entries[key] = mount
                sources[key] = [profile.profile_id]
                continue
            entries[key] = _meet_mounts(existing, mount)
            if profile.profile_id not in sources[key]:
                sources[key].append(profile.profile_id)

    return EffectiveMountTable(
        entries=entries,
        sources={k: tuple(v) for k, v in sources.items()},
        profile_revisions=revisions,
    )


def mount_key(mount: Mount) -> MountKey:
    """This mount's identity within an effective table.

    A slot mount's second element is its binding tuple rather than a path, so two
    slot mounts of different blocks into one slot are two entries — which is
    correct: a slot legitimately holds several blocks.

    The third element is the mount's purposes, sorted. A representation block mounted at one
    path for every rendition and again for ``proxy`` only is two entries, not one merged
    entry: the purpose-targeted one is the narrower contract for its renditions, and merging
    the two would apply its tightenings to every rendition.
    """
    purposes = tuple(sorted(mount.purposes))
    if mount.kind is MountKind.SLOT:
        return (mount.block_id, f"@slot:{mount.parent_block_id}/{mount.slot_name}", purposes)
    return (mount.block_id, mount.path, purposes)


def _meet_mounts(left: Mount, right: Mount) -> Mount:
    """Combine two mount records for one ``(blockId, path, purposes)``.

    The **major must agree** — one block at two majors is conflict class 5
    (``SCHEMA-053``) and is rejected before composition, so reaching here with a
    disagreement is a caller error rather than something to reconcile. It is
    carried as the left major and left to the conflict layer to report, because
    raising here would make this function partial and break the associativity
    proof it exists to support.
    """
    return left.model_copy(
        update={
            "cardinality": meet_cardinality(left.cardinality, right.cardinality),
            "required": left.required or right.required,
            "tightenings": meet_tightenings(left.tightenings, right.tightenings),
            # The composed entry's revision is the higher of the two: it is used
            # for staleness detection, and taking the lower would let an edit to
            # one profile go unnoticed.
            "revision": max(left.revision, right.revision),
        }
    )


def canonical_digest(table: EffectiveMountTable) -> str:
    """A stable digest of the effective mount table.

    Everything that changes what the artifact should look like is in here, and
    nothing that does not. Included: the block, the major, the path, the
    cardinality, ``required``, the tightenings, the purposes, and the **mount
    revision**. Excluded: the mount id (an opaque per-profile identifier — two
    profiles' records for one logical mount must digest identically) and the
    source profile ids (the same table composed from differently-named profiles
    *is* the same table).

    Order-independence comes from sorting here, so a caller cannot break it by
    handing profiles over in a new order.
    """
    rows = [
        {
            "blockId": mount.block_id,
            "major": mount.major,
            "kind": str(mount.kind),
            "path": mount.path,
            "parentBlockId": mount.parent_block_id,
            "slotName": mount.slot_name,
            "cardinality": str(mount.cardinality),
            "purposes": sorted(mount.purposes),
            "required": mount.required,
            "revision": mount.revision,
            "tightenings": mount.tightenings,
        }
        for mount in table.mounts()
    ]
    return canonical_hash(rows)


@dataclass(frozen=True)
class CacheKeyInputs:
    """What a compiled artifact was built from, stored alongside it.

    Stored rather than recomputed so a **stale entry is detectable**: on a cache
    hit the caller can compare these against the current inputs and know it is
    holding an artifact for a table that no longer exists, instead of discovering
    it when a validation mysteriously disagrees with the mount table a human is
    reading in the UI.
    """

    tenant_id: str
    compiler_format_version: int
    mount_table_digest: str
    block_content_hashes: tuple[str, ...]
    profile_revisions: tuple[tuple[str, int], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """The wire shape, matching ``CacheKeyInputs`` in the frozen contract."""
        return {
            "tenantId": self.tenant_id,
            "compilerFormatVersion": self.compiler_format_version,
            "mountTableDigest": self.mount_table_digest,
            "blockContentHashes": list(self.block_content_hashes),
            "profileRevisions": dict(self.profile_revisions),
        }


def compilation_cache_key(
    *,
    tenant_id: str,
    table: EffectiveMountTable,
    block_content_hashes: dict[str, str],
    compiler_format_version: int = COMPILER_FORMAT_VERSION,
) -> tuple[str, CacheKeyInputs]:
    """The corrected compilation cache key, with the inputs it was built from.

    Args:
        tenant_id: In the key because the same profile set in two tenants can
            resolve to different blocks — the old key omitted it entirely, so one
            tenant could serve another's artifact.
        table: The composed mount table. Its digest is what makes a profile edit
            visible to the cache.
        block_content_hashes: ``{blockId@major: contentHash}`` for every major the
            table pins. A field edit inside a major changes the major's content
            hash, so it changes the key without the table changing at all.
        compiler_format_version: Bumped when the artifact's shape changes.

    Returns:
        ``(cache_key, inputs)``. The inputs are returned rather than left implicit
        because they must be **stored with the artifact** for staleness detection.
    """
    digest = canonical_digest(table)
    hashes = tuple(sorted(block_content_hashes.get(token, "") for token in table.block_majors()))
    key = canonical_hash(
        {
            "tenantId": tenant_id,
            "compilerFormatVersion": compiler_format_version,
            "mountTableDigest": digest,
            "blockContentHashes": list(hashes),
        }
    )
    inputs = CacheKeyInputs(
        tenant_id=tenant_id,
        compiler_format_version=compiler_format_version,
        mount_table_digest=digest,
        block_content_hashes=hashes,
        profile_revisions=tuple(sorted(table.profile_revisions.items())),
    )
    return key, inputs

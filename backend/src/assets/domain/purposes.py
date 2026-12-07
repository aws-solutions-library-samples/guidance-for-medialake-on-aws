"""The global representation-purpose registry — one closed vocabulary, two levels.

A purpose is a ``(type, subtype)`` pair, spelled ``type/subtype`` everywhere it
crosses a boundary (``proxy/viewing``, ``source/original``). The registry below is
the ONLY place purposes are defined; nothing else may invent one.

Why two levels rather than the flat set this replaces
----------------------------------------------------
**A consumer can say "any proxy will do" once.** The flat vocabulary forced a
caller to enumerate every acceptable purpose, so a node's list went stale the day
a new proxy subtype shipped — and the shipped nodes had already started hardcoding
eight-entry orderings in their manifests to work around it.

**The source-is-not-delivery invariant becomes structural.** The flat resolver
carried a special-case guard that stripped ``source_original`` out of the eligible
set unless the caller asked for it by name. With a type axis there is nothing to
strip: a request for ``proxy/viewing`` cannot match a ``source/*`` purpose because
the types differ. The guard is deleted rather than reimplemented.

**It collapses the dual-tag hack.** The flat set carried both ``source_original``
("this is lineage") and ``original`` ("this is servable") as separate purposes on
the *same bytes*, so the resolver had to reason about representations tagged both.
That is one purpose and one question about delivery, not two purposes. A caller
that wants the ingested bytes now names ``source/original`` explicitly, which is
the same thing the dual tag was simulating, minus the second tag.

Mapping from the flat spelling this replaces
--------------------------------------------
=====================  =====================
flat                   ``type/subtype``
=====================  =====================
``source_original``    ``source/original``
``original``           ``source/original``   (the dual tag is gone — see above)
``master``             ``master/preservation``
``mezzanine``          ``master/mezzanine``
``viewing_proxy``      ``proxy/viewing``
``editing_proxy``      ``proxy/editing``
``web_preview``        ``proxy/web``
(new, 2026-11)         ``proxy/reframe``
``audio_stem``         ``stem/audio``
``thumbnail``          ``still/thumbnail``
``scrub_filmstrip``    ``still/filmstrip``
=====================  =====================
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# The first level is shared with the schema service, which validates mount purposes
# against it; re-exported here so every existing import keeps working.
from shared_utilities.purposes import PurposeType

_SEPARATOR = "/"


@dataclass(frozen=True, slots=True, order=True)
class Purpose:
    """One registered ``type/subtype`` pair."""

    type: PurposeType
    subtype: str

    def __str__(self) -> str:
        return f"{self.type.value}{_SEPARATOR}{self.subtype}"

    @classmethod
    def parse(cls, value: str) -> Purpose:
        """Parse ``type/subtype``, rejecting anything not in the registry.

        Rejects an unregistered pair rather than accepting it, because the whole
        point of a closed vocabulary is that a typo fails at the boundary instead
        of becoming a representation nothing will ever resolve.
        """
        if not isinstance(value, str) or _SEPARATOR not in value:
            raise UnknownPurposeError(
                f"purpose must be spelled 'type{_SEPARATOR}subtype', got {value!r}"
            )
        type_text, _, subtype = value.partition(_SEPARATOR)
        try:
            purpose = cls(PurposeType(type_text), subtype)
        except ValueError as exc:
            raise UnknownPurposeError(f"unknown purpose type in {value!r}") from exc
        if purpose not in _REGISTRY:
            raise UnknownPurposeError(f"unknown purpose {value!r}")
        return purpose


class UnknownPurposeError(ValueError):
    """A purpose outside the registry was supplied at a boundary."""


class PurposeForbiddenError(ValueError):
    """A representation's purpose set would violate an invariant."""


@dataclass(frozen=True, slots=True)
class PurposeSpec:
    """What the platform knows about one purpose beyond its name."""

    purpose: Purpose
    #: One line, shown in authoring UIs and used to explain a resolve refusal.
    description: str


def _spec(type_: PurposeType, subtype: str, description: str) -> tuple[Purpose, PurposeSpec]:
    purpose = Purpose(type_, subtype)
    return purpose, PurposeSpec(purpose=purpose, description=description)


# ---------------------------------------------------------------------------
# The registry
#
# DECLARATION ORDER IS THE PREFERENCE ORDER used when a caller wildcards a whole
# type (``accepts: ["proxy"]`` -> viewing, then editing, then web). Keeping the
# rank implicit in the order — rather than as an explicit integer beside each
# entry — means there is no second thing to keep consistent with the first.
#
# A new subtype goes at the END of its type's group, so a request for a bare type
# keeps preferring what it preferred before: the audio-only ``proxy/audio`` must
# never outrank the ``proxy/viewing`` a video plays from.
# ---------------------------------------------------------------------------

_REGISTRY: dict[Purpose, PurposeSpec] = dict(
    (
        _spec(PurposeType.SOURCE, "original", "The bytes exactly as ingested. Never delivered."),
        _spec(PurposeType.MASTER, "preservation", "The authoritative high-quality copy."),
        _spec(PurposeType.MASTER, "mezzanine", "A high-quality intermediate for further work."),
        _spec(PurposeType.MASTER, "audio", "A lossless audio master, kept exactly as delivered."),
        _spec(PurposeType.PROXY, "viewing", "The watchable copy the player and grid use."),
        _spec(PurposeType.PROXY, "editing", "A frame-accurate copy to cut against."),
        _spec(PurposeType.PROXY, "web", "A small copy for embeds and previews."),
        _spec(PurposeType.PROXY, "audio", "The compressed full-mix listening copy."),
        # 2.4.0 social reframing: a rendition at ANOTHER aspect ratio (9:16, 1:1, ...).
        # Last in the proxy group so a bare ``proxy`` request never prefers a cropped
        # copy over the viewing proxy; the ratio rides on ``technical.reframe``.
        _spec(PurposeType.PROXY, "reframe", "A copy reframed to another aspect ratio."),
        _spec(PurposeType.STEM, "audio", "One separated audio track, never the full mix."),
        _spec(PurposeType.STILL, "poster", "The single representative frame."),
        _spec(PurposeType.STILL, "thumbnail", "The grid and list image."),
        _spec(PurposeType.STILL, "filmstrip", "The scrub-bar frame sequence."),
        _spec(PurposeType.TEXT, "caption", "Timed text for playback."),
        _spec(PurposeType.TEXT, "transcript", "The full text of the spoken essence."),
        _spec(PurposeType.ANALYSIS, "speech", "16 kHz mono PCM derived for speech models."),
        _spec(PurposeType.ANALYSIS, "audio", "48 kHz 16-bit stereo PCM derived for audio models."),
    )
)

#: The purpose an ingest registers when nothing else is claimed.
SOURCE_ORIGINAL = str(Purpose(PurposeType.SOURCE, "original"))
DEFAULT_INGEST_PURPOSES = [SOURCE_ORIGINAL]

#: The purpose for a representation ATTACHED to an asset that already has one.
#:
#: Not ``source/original``: that means the bytes exactly as this asset was
#: ingested, and there is only ever one such set. A re-container of the same
#: content, or a derived copy landing on an existing asset, is a high-quality
#: intermediate — which is what ``master/mezzanine`` says.
#:
#: This exists because the attach paths hardcoded the bare types ``"source"`` and
#: ``"derived"``, neither of which is a registered ``type/subtype`` and neither of
#: which parses. Every attach without an explicit purpose tag 400'd with
#: *"purpose must be spelled 'type/subtype'"*, which is how the branch was found
#: never to have run.
MASTER_MEZZANINE = str(Purpose(PurposeType.MASTER, "mezzanine"))
DEFAULT_ATTACHED_PURPOSES = [MASTER_MEZZANINE]

#: Types whose purposes may never co-exist with ``source/original`` on one
#: representation. Mastering is a transcode: if the bytes are the arrived bytes
#: they are not also a master, and tagging them so loses the only record of what
#: was actually received. Register a derived representation instead.
TYPES_INCOMPATIBLE_WITH_SOURCE = frozenset({PurposeType.MASTER})


def all_purposes() -> tuple[Purpose, ...]:
    """Every registered purpose, in declaration (preference) order."""
    return tuple(_REGISTRY)


def describe(purpose: Purpose) -> str:
    """The one-line description, for authoring UIs and refusal messages."""
    return _REGISTRY[purpose].description


def subtypes_of(type_: PurposeType) -> tuple[Purpose, ...]:
    """Every registered purpose of one type, in preference order."""
    return tuple(p for p in _REGISTRY if p.type is type_)


def expand_accepts(accepts: Sequence[str]) -> tuple[Purpose, ...]:
    """Expand an ordered acceptance list into an ordered, de-duplicated purpose list.

    Each entry is either an exact ``type/subtype`` or a bare ``type`` standing for
    every subtype of that type, expanded in registry order. Caller order is the
    caller's preference and is preserved; a purpose reached twice keeps its first
    (strongest) position.

    This is deliberately NOT a fallback. Nothing has failed and nothing is being
    retried — the caller stated a preference order up front, one resolve pass walks
    it, and the answer reports which entry matched. A fallback is invisible; a
    declared order is in the manifest and in the response.
    """
    if isinstance(accepts, str):
        raise UnknownPurposeError("accepts must be a list of purposes, not a single string")
    if not accepts:
        raise UnknownPurposeError("accepts must name at least one purpose")

    ordered: list[Purpose] = []
    seen: set[Purpose] = set()
    for entry in accepts:
        if not isinstance(entry, str) or not entry:
            raise UnknownPurposeError(f"invalid accepts entry {entry!r}")
        if _SEPARATOR in entry:
            candidates: tuple[Purpose, ...] = (Purpose.parse(entry),)
        else:
            try:
                type_ = PurposeType(entry)
            except ValueError as exc:
                raise UnknownPurposeError(f"unknown purpose type {entry!r}") from exc
            candidates = subtypes_of(type_)
        for purpose in candidates:
            if purpose not in seen:
                seen.add(purpose)
                ordered.append(purpose)
    return tuple(ordered)


def parse_purposes(values: Iterable[str]) -> tuple[Purpose, ...]:
    """Parse a representation's stored purpose list, rejecting unknown entries."""
    return tuple(Purpose.parse(value) for value in values)


def order_purposes(purposes: Iterable[str]) -> list[str]:
    """Return a representation's purposes in a deterministic registry order.

    Stored so a read is stable and a diff is meaningful; registry order rather
    than alphabetical so the list reads source-first, most-derived-last.
    """
    parsed = set(parse_purposes(purposes))
    return [str(p) for p in _REGISTRY if p in parsed]


def assert_reclassify_allowed(
    *,
    current: Sequence[str],
    add: Sequence[str] | None = None,
    remove: Sequence[str] | None = None,
) -> None:
    """Assert that a purpose-set change keeps the source invariants.

    Refuses to:

    * empty the set — a representation with no purpose can never be resolved,
      so it is unreachable bytes rather than a valid state;
    * un-source a ``source/original`` representation — the record of what was
      actually ingested is the one fact nothing else can reconstruct;
    * add a ``master/*`` purpose to a representation that still carries
      ``source/original`` (see :data:`TYPES_INCOMPATIBLE_WITH_SOURCE`).
    """
    added = parse_purposes(add or [])
    removed = parse_purposes(remove or [])
    result = (set(parse_purposes(current)) | set(added)) - set(removed)

    if not result:
        raise PurposeForbiddenError("resulting purposes set may not be empty")

    source_original = Purpose(PurposeType.SOURCE, "original")
    currently_source = source_original in set(parse_purposes(current))
    if currently_source and source_original not in result:
        raise PurposeForbiddenError(f"a {source_original} representation may not be un-sourced")

    if source_original in result:
        # Inspected on the RESULT, not on `added`. The invariant is a property of the
        # final set, and checking only the additions made it bypassable from the other
        # direction: adding `master/*` to a source representation was refused, while
        # adding `source/original` to an existing `master/*` produced exactly the same
        # illegal pair and was allowed through.
        conflicting = {p for p in result if p.type in TYPES_INCOMPATIBLE_WITH_SOURCE}
        if conflicting:
            spelled = ", ".join(sorted(str(p) for p in conflicting))
            raise PurposeForbiddenError(
                f"{source_original} cannot coexist with {spelled} on one representation; "
                "register a derived representation instead"
            )

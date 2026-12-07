"""Handle contract — what a port carries, in terms a person can read.

**The problem this replaces.** A handle declared `types: [str]` drawn from no
closed set. 164 node versions had invented 45 distinct strings, 36 of them
outside the canonical `DataType` enum: `s3_uri`, `face_clusters`,
`shot_embed_plan`, and — the tell — both `identity_overlay` and
`face_identity_overlay`, which can never connect to each other because the
compatibility rule for an unknown type is string equality. A user asking "can
this output feed that input?" faced a 45-word vocabulary, 9 colours, 3
compatibility rules, and 130 of 163 inputs typed `any`, which says nothing.

**Two questions, separated.** The old single `types` list conflated them:

1. *Transport* — "is this media, text, a structured record, a trigger, an
   error?" A closed set of ten :class:`HandleKind` values. Colour, glyph and the
   basic compatibility rule derive from this, and it is small enough to put in a
   legend and learn once. A handle may accept SEVERAL kinds (`kinds`), because
   "the source media, or a pointer to it" is one real port, not two.

2. *Payload identity* — "is this specifically a set of face clusters?" A named
   :attr:`Handle.shape`. Optional, and compared only when BOTH sides declare one.
   This is where the 36 invented types went, so the strictness they were
   accidentally providing is preserved rather than flattened away.

**Compatibility** is then one sentence: some kind on each side must be
compatible, and if both sides name a shape, the shapes must match.

**Nothing puts bytes on an edge.** Every payload is JSON; `audio` means "this
identifies audio essence", which is why the old `s3_uri` type always appeared
alongside an essence type and is not a kind of its own — it was describing the
encoding of a reference, not what the port carries.

**What an output carries** is :class:`OutputField`: the fields reachable under
``{{nodes.<alias>.output.…}}``. It was prose — transcribe-audio's output
description is a 600-character paragraph enumerating ``output.text``,
``output.segments`` and nine more. Prose cannot drive a reference picker, cannot
be checked against a body that reads ``output.segmnets``, and cannot be shown
beside the port a user is about to connect. As data it does all three.

**The legacy ``types`` list is derived**, never authored, exactly as
``config_schema`` is derived from ``parameters`` (R4/G4): 1,919 edge ``dataType``
values and 62 backend modules read it. :func:`derived_types` is its only writer
and a gate proves the mirror agrees.

B).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from shared_utilities.node_conditions import ConditionField


class HandleKind(StrEnum):
    """What a port carries, in transport terms. Closed set; the whole legend.

    Deliberately ten. Anything more specific is a :attr:`Handle.shape`, not a
    kind — a `face_clusters` output is a structured record that happens to hold
    face clusters, and a reader who knows "structured record" plus the field list
    knows everything a 45-colour legend could have told them.
    """

    #: Control flow only, no payload: what a trigger emits.
    TRIGGER = "trigger"
    #: Media essence, unspecified which — the supertype of the three below.
    MEDIA = "media"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    #: Human-readable text: transcripts, captions, documents, prompts.
    TEXT = "text"
    #: A structured record — JSON-shaped, with fields worth naming in `output_schema`.
    DATA = "data"
    #: A pointer to a platform object: a representation, an artifact manifest, a
    #: model id, a registerable component. Not media essence (that is `media`).
    REFERENCE = "reference"
    #: Async job control: the handle you wait on, the completion you resume from.
    JOB = "job"
    #: A failure path. Only ever connects to an error input.
    ERROR = "error"
    #: Explicitly unconstrained. Honest for pass-through nodes; a smell elsewhere.
    ANY = "any"


#: `media` is the supertype of the three essence kinds, in both directions: a
#: `media` input accepts an `image` output, and an `image` input accepts a
#: `media` output. The second direction is a deliberate looseness carried over
#: from the original rules — without it no generic media producer could feed
#: anything.
MEDIA_SUBKINDS: frozenset[HandleKind] = frozenset(
    {HandleKind.IMAGE, HandleKind.VIDEO, HandleKind.AUDIO}
)

#: Kinds that connect only to themselves, not even to `any`: a trigger is not
#: data, and an error is not a result.
EXCLUSIVE_KINDS: frozenset[HandleKind] = frozenset({HandleKind.TRIGGER, HandleKind.ERROR})

#: One line per kind, shown in the canvas legend and the port hover card. Keyed
#: by kind so the UI never invents its own wording for the same concept.
KIND_BLURBS: dict[HandleKind, str] = {
    HandleKind.TRIGGER: "Starts the pipeline. Carries no data.",
    HandleKind.MEDIA: "Media essence — an image, video or audio file.",
    HandleKind.IMAGE: "An image file.",
    HandleKind.VIDEO: "A video file.",
    HandleKind.AUDIO: "An audio file.",
    HandleKind.TEXT: "Text — a transcript, caption, document or prompt.",
    HandleKind.DATA: "A structured record. Its fields are listed below.",
    HandleKind.REFERENCE: "A pointer to something stored elsewhere.",
    HandleKind.JOB: "Async job control — a handle to wait on, or its completion.",
    HandleKind.ERROR: "A failure path. Connects only to an error input.",
    HandleKind.ANY: "Anything. This port does not constrain what it accepts.",
}


def kinds_compatible(source: HandleKind, target: HandleKind) -> bool:
    """Whether one source kind may feed one target kind.

    Four rules, in order — the whole of it, so a tooltip can state the reason:

    1. Identical kinds connect.
    2. `trigger` and `error` connect to nothing else, not even `any`.
    3. `any` on either side connects to anything (rule 2 having returned already).
    4. `media` and its subkinds connect in both directions.
    """
    if source == target:
        return True
    if source in EXCLUSIVE_KINDS or target in EXCLUSIVE_KINDS:
        return False
    if HandleKind.ANY in (source, target):
        return True
    if source == HandleKind.MEDIA and target in MEDIA_SUBKINDS:
        return True
    return target == HandleKind.MEDIA and source in MEDIA_SUBKINDS


class OutputField(BaseModel):
    """One field reachable under ``{{nodes.<alias>.output.…}}``.

    `path` is dotted and may name a list element's field with ``[]`` — e.g.
    ``segments[].payload.speaker`` — so a nested payload is expressible without a
    recursive schema, and so the reference picker can offer exactly the string an
    author would otherwise hand-type.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    #: JSON-ish type of the value at `path`, for the picker's type column.
    type: str = Field(default="string")
    #: One line, written for the person choosing it. Required: a field nobody can
    #: describe is a field nobody should be told to wire.
    description: str = Field(min_length=1)
    #: A realistic value, shown as a hint.
    example: str | None = None

    @model_validator(mode="after")
    def _check_path(self) -> OutputField:
        if self.path.startswith(("output.", "$")):
            msg = (
                f"output field path {self.path!r} must be relative to the output "
                "(write 'segments[].payload' — the 'output.' prefix is implied)"
            )
            raise ValueError(msg)
        if " " in self.path:
            msg = f"output field path {self.path!r} must not contain spaces"
            raise ValueError(msg)
        return self


class Handle(BaseModel):
    """An input or output port.

    Supersedes the old ``{name, types, label, description}``: `types` is derived
    from `kinds` + `shape` (:func:`derived_types`), never authored.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    #: What this port carries. Several when the port genuinely accepts several —
    #: "the source audio, or a video to take the audio from". The FIRST is the
    #: primary: it drives the glyph and colour.
    kinds: list[HandleKind] = Field(min_length=1)
    #: Named payload identity, compared only when both sides declare one. This is
    #: what the old invented types named (`face_clusters`, `review_decision`).
    shape: str | None = None
    label: str = Field(min_length=1)
    #: What flows here, for a person.
    description: str = ""
    required: bool = True
    max_connections: int = -1
    #: Outputs only: the fields a consumer may reference. Drives the reference
    #: picker, the port hover card, and the shipped-body reference check.
    output_schema: list[OutputField] = Field(default_factory=list)
    #: Outputs only: the configurations in which this port can fire (a node
    #: condition). Absent: every configuration.
    fires_when: ConditionField | None = None

    @model_validator(mode="before")
    @classmethod
    def _label_defaults_to_name(cls, data: Any) -> Any:
        """A port always has a label; absent one, its name is it.

        Every shipped manifest carries a real label. This keeps the field required
        in the model (the canvas must never render a port with no caption) without
        making every programmatic construction repeat the obvious.
        """
        if isinstance(data, dict) and not data.get("label") and data.get("name"):
            data = {**data, "label": data["name"]}
        return data

    @property
    def primary_kind(self) -> HandleKind:
        """The kind the UI draws: glyph, colour, legend entry."""
        return self.kinds[0]

    @model_validator(mode="after")
    def _check(self) -> Handle:
        if len(set(self.kinds)) != len(self.kinds):
            msg = f"handle {self.name!r}: duplicate kinds {self.kinds}"
            raise ValueError(msg)
        exclusive = [k for k in self.kinds if k in EXCLUSIVE_KINDS]
        if exclusive and len(self.kinds) > 1:
            msg = (
                f"handle {self.name!r}: {exclusive[0].value} cannot be combined with "
                "another kind — it connects only to itself"
            )
            raise ValueError(msg)
        if HandleKind.ANY in self.kinds and len(self.kinds) > 1:
            msg = (
                f"handle {self.name!r}: 'any' already accepts everything, so listing it "
                f"beside {[k.value for k in self.kinds if k != HandleKind.ANY]} says less, "
                "not more — declare the specific kinds, or only 'any'"
            )
            raise ValueError(msg)
        if self.shape is not None and not self.shape.strip():
            msg = f"handle {self.name!r}: shape must be a non-empty name or absent"
            raise ValueError(msg)
        if any(k in EXCLUSIVE_KINDS for k in self.kinds) and self.output_schema:
            msg = (
                f"handle {self.name!r}: a {self.kinds[0].value} handle carries no payload, "
                "so it cannot declare output_schema"
            )
            raise ValueError(msg)
        paths = [f.path for f in self.output_schema]
        dupes = sorted({p for p in paths if paths.count(p) > 1})
        if dupes:
            msg = f"handle {self.name!r}: duplicate output field path(s) {dupes}"
            raise ValueError(msg)
        return self


def derived_types(handle: Handle) -> list[str]:
    """The legacy ``types`` list for one handle — the ONLY writer of it.

    The kinds, plus the shape when one is named, reproducing the string-equality
    behaviour the 36 invented types relied on while authors declare kinds +
    shape. Kind order is preserved because several tests and the edge `dataType`
    compare the first element.
    """
    out = [k.value for k in handle.kinds]
    if handle.shape is not None:
        out.append(handle.shape)
    return out


def handles_compatible(source: Handle, target: Handle) -> bool:
    """Whether a connection from `source` to `target` is allowed.

    One sentence: some kind on each side must be compatible, and if both name a
    shape, the shapes must match.
    """
    if not any(kinds_compatible(s, t) for s in source.kinds for t in target.kinds):
        return False
    if source.shape is not None and target.shape is not None:
        return source.shape == target.shape
    return True


class Rejection(BaseModel):
    """Why a connection was refused, in terms the UI can render verbatim."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str


def _join(kinds: list[HandleKind]) -> str:
    values = [k.value for k in kinds]
    if len(values) == 1:
        return values[0]
    return f"{', '.join(values[:-1])} or {values[-1]}"


def explain(source: Handle, target: Handle) -> Rejection | None:
    """`None` when allowed; otherwise the reason, phrased for a person.

    Every rule that can say no says why, naming both sides — the UI used to
    answer yes/no and leave the user guessing.
    """
    src_exclusive = [k for k in source.kinds if k in EXCLUSIVE_KINDS]
    tgt_exclusive = [k for k in target.kinds if k in EXCLUSIVE_KINDS]
    if src_exclusive or tgt_exclusive:
        if source.kinds != target.kinds:
            kind = (src_exclusive or tgt_exclusive)[0]
            return Rejection(
                code="HANDLE_KIND_EXCLUSIVE",
                message=(
                    f"a {kind.value} connects only to another {kind.value} — "
                    f"{source.label} carries {_join(source.kinds)}, "
                    f"{target.label} accepts {_join(target.kinds)}"
                ),
            )
        return None
    if not handles_compatible(source, target):
        if not any(kinds_compatible(s, t) for s in source.kinds for t in target.kinds):
            return Rejection(
                code="HANDLE_KIND_MISMATCH",
                message=(
                    f"{target.label} accepts {_join(target.kinds)}, "
                    f"and {source.label} carries {_join(source.kinds)}"
                ),
            )
        return Rejection(
            code="HANDLE_SHAPE_MISMATCH",
            message=(
                f"both carry {_join(target.kinds)}, but {target.label} expects "
                f"{target.shape} and {source.label} carries {source.shape}"
            ),
        )
    return None

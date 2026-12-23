"""Render prompt content into the provider-agnostic intermediate representation.

This module is the boundary the design rests on: it turns a body plus variable
values into IR messages of text and media parts, and it knows nothing about
Bedrock, Fireworks, fal.ai or TwelveLabs. If a provider field name ever appears
here, the separation has leaked and the Models Service has lost its ability to
retarget a prompt.

Render sequence:

1. validate the values and apply defaults (``validation.validate_and_merge_values``)
2. compile the body into pieces (``compiler.render_body``)
3. assemble messages: ``{{role}}`` starts one, a ``messages`` variable splices its
   turns, ``{{media}}``/``{{voice}}`` become media parts, ``{{outputSchema}}``
   renders the resolved schema, ``{{cache}}`` marks a boundary
4. attach unplaced media variables by purpose at the end of the last user message

5. place the automatic cache boundary at the end of the fixed prefix when the
   author placed none
6. for a transcript segmentation prompt, append the generated timeline rules where
   ``{{outputSchema}}`` was placed (default: the end)

Pure Python, no AWS imports.

"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from domain.compiler import Piece, RenderBudget, estimate_tokens, render_body
from domain.models import (
    LIBRARY_VARIABLE_TYPES,
    MEDIA_VARIABLE_TYPES,
    Accepts,
    AssetRef,
    CacheMode,
    IntermediateRepresentation,
    IrMessage,
    LibraryRef,
    MediaPart,
    PromptContent,
    PromptType,
    TextPart,
    TimeSource,
    ValidationIssue,
    Variable,
)
from domain.segmentation import render_timelines
from domain.validation import MAX_CACHE_MARKERS, validate_and_merge_values

_ROLES = ("system", "user", "assistant", "tool")


@dataclass
class RenderOutcome:
    ir: IntermediateRepresentation
    estimated_tokens: int = 0
    warnings: list[ValidationIssue] = field(default_factory=list)
    #: Names of media variables the body placed, so callers can tell which were attached.
    placed_media: list[str] = field(default_factory=list)


class _Assembler:
    def __init__(self, content: PromptContent, values: dict[str, Any]) -> None:
        self.content = content
        self.values = values
        self.by_name = {v.name: v for v in content.variables}
        self.messages: list[IrMessage] = []
        self.current: IrMessage | None = None
        self.placed_media: list[str] = []
        self.explicit_cache = False
        self.first_variable_seen = False
        self.cache_count = 0
        self.warnings: list[ValidationIssue] = []
        #: (message index, part index) of the automatic cache boundary — the last
        #: text part before the first variable reference.
        self.auto_boundary: tuple[int, int] | None = None
        #: Set when the next text must start a new part (the fixed prefix just ended).
        self._break_text = False
        self.output_schema_placed = False

    # -- message handling ----------------------------------------------------
    def _ensure(self, role: str = "user") -> IrMessage:
        if self.current is None:
            self.current = IrMessage(role=role)  # type: ignore[arg-type]
            self.messages.append(self.current)
        return self.current

    def start_role(self, role: str) -> None:
        if self.current is not None and not self.current.parts:
            # ``{{role "system"}}`` right after another role tag: reuse the empty message.
            self.current.role = role  # type: ignore[assignment]
            return
        self.current = IrMessage(role=role)  # type: ignore[arg-type]
        self.messages.append(self.current)

    def add_text(self, text: str) -> None:
        if not text:
            return
        msg = self._ensure()
        last = msg.parts[-1] if msg.parts else None
        if isinstance(last, TextPart) and not last.cache_boundary and not self._break_text:
            last.text += text
        else:
            msg.parts.append(TextPart(text=text))
        self._break_text = False

    def add_media(self, piece: Piece) -> None:
        # ``{{media this}}`` under ``{{#each this.frames}}`` is declared as ``shots.frames``;
        # a plain ``{{media photo}}`` as ``photo``.
        var = self.by_name.get(piece.name) or self.by_name.get(piece.root)
        if var is None:
            return
        for part in media_parts(var, piece.value, name=piece.name):
            self._ensure().parts.append(part)
        if var.name not in self.placed_media:
            self.placed_media.append(var.name)

    def add_messages(self, piece: Piece) -> None:
        turns = piece.value if isinstance(piece.value, list) else []
        var = self.by_name.get(piece.root)
        if var is not None and var.window is not None and var.window >= 0:
            turns = turns[-var.window :] if var.window else []
        # Close the current message so the spliced turns keep their own roles.
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            role = str(turn.get("role", "user"))
            if role not in _ROLES:
                role = "user"
            message = IrMessage(role=role)  # type: ignore[arg-type]
            content = turn.get("content")
            parts = turn.get("parts")
            if isinstance(content, str) and content:
                message.parts.append(TextPart(text=content))
            if isinstance(parts, list):
                for raw in parts:
                    if not isinstance(raw, dict):
                        continue
                    if "text" in raw:
                        message.parts.append(TextPart(text=str(raw["text"])))
                    elif (
                        raw.get("type") in MEDIA_VARIABLE_TYPES or "assetId" in raw or "url" in raw
                    ):
                        ref = asset_ref(raw, None)
                        if ref is not None:
                            message.parts.append(
                                MediaPart(type=str(raw.get("type") or "image"), ref=ref)  # type: ignore[arg-type]
                            )
            self.messages.append(message)
        self.current = None

    def add_cache(self) -> None:
        self.explicit_cache = True
        if self.content.cache == CacheMode.OFF:
            return
        self.cache_count += 1
        if self.cache_count > MAX_CACHE_MARKERS:
            return
        msg = self._ensure()
        if msg.parts and isinstance(msg.parts[-1], TextPart):
            msg.parts[-1].cache_boundary = True
        else:
            msg.parts.append(TextPart(text="", cache_boundary=True))

    def mark_first_variable(self) -> None:
        if self.first_variable_seen:
            return
        self.first_variable_seen = True
        self._break_text = True
        if self.current is not None and self.current.parts:
            self.auto_boundary = (len(self.messages) - 1, len(self.current.parts) - 1)
        elif self.messages:
            # Boundary falls at the end of the previous message.
            for mi in range(len(self.messages) - 1, -1, -1):
                if self.messages[mi].parts:
                    self.auto_boundary = (mi, len(self.messages[mi].parts) - 1)
                    break

    # -- finishing -----------------------------------------------------------
    def attach_unplaced_media(self) -> None:
        unplaced = [
            v
            for v in self.content.variables
            if (v.is_media or v.is_library)
            and v.name not in self.placed_media
            and self.values.get(v.name) is not None
        ]
        if not unplaced:
            return
        target = next((m for m in reversed(self.messages) if m.role == "user"), None)
        if target is None:
            target = IrMessage(role="user")
            self.messages.append(target)
        for var in unplaced:
            target.parts.extend(media_parts(var, self.values.get(var.name), name=var.name))

    def place_auto_cache(self) -> None:
        if self.content.cache == CacheMode.OFF or self.explicit_cache:
            return
        if self.auto_boundary is None:
            # No variable reference at all: the whole prompt is fixed; cache it entirely.
            for message in reversed(self.messages):
                for part in reversed(message.parts):
                    if isinstance(part, TextPart) and part.text:
                        part.cache_boundary = True
                        return
            return
        mi, pi = self.auto_boundary
        part = self.messages[mi].parts[pi]
        if isinstance(part, TextPart):
            part.cache_boundary = True
        else:
            self.messages[mi].parts.insert(pi + 1, TextPart(text="", cache_boundary=True))

    def finish(self) -> list[IrMessage]:
        return [m for m in self.messages if m.parts]


def asset_ref(value: Any, accepts: Accepts | None) -> AssetRef | None:
    """An :class:`AssetRef` from a caller value: ``{assetId, accepts?}`` or a URL."""
    if isinstance(value, str):
        return AssetRef(kind="url", url=value)
    if isinstance(value, dict):
        asset_id = value.get("assetId") or value.get("asset_id")
        if asset_id:
            raw = value.get("accepts")
            return AssetRef(
                kind="asset", asset_id=str(asset_id), accepts=Accepts(raw) if raw else accepts
            )
        url = value.get("url")
        if url:
            return AssetRef(kind="url", url=str(url))
    return None


def media_parts(var: Variable, value: Any, *, name: str) -> list[MediaPart]:
    """The IR media parts for one variable value (a single item or a list)."""
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    parts: list[MediaPart] = []
    for item in items:
        if var.type in LIBRARY_VARIABLE_TYPES:
            parts.append(_library_part(var, item, name))
            continue
        ref = asset_ref(item, var.effective_accepts)
        if ref is None:
            continue
        parts.append(
            MediaPart(
                type=var.type.value,  # type: ignore[arg-type]
                name=name,
                purpose=var.purpose,
                control_type=var.control_type,
                strength=var.strength,
                ref=ref,
            )
        )
    return parts


def _library_part(var: Variable, item: Any, name: str) -> MediaPart:
    kind = var.type.value
    if isinstance(item, dict):
        collection = item.get("collectionId") or item.get("collection_id")
        if collection:
            return MediaPart(
                type=kind,  # type: ignore[arg-type]
                name=name,
                library=LibraryRef(collection_id=str(collection), kind=kind),  # type: ignore[arg-type]
            )
        resource = item.get("resourceId") or item.get("resource_id")
        return MediaPart(type=kind, name=name, resource_id=str(resource or ""))  # type: ignore[arg-type]
    return MediaPart(type=kind, name=name, resource_id=str(item))  # type: ignore[arg-type]


def render_output_schema(schema: dict[str, Any] | None) -> str:
    """``{{outputSchema}}`` as text: the schema verbatim."""
    if not schema:
        return ""
    return "Answer with JSON that conforms to this JSON Schema:\n" + json.dumps(
        schema, indent=2, ensure_ascii=False
    )


def render(
    content: PromptContent,
    *,
    values: dict[str, Any],
    resolved_output_schema: dict[str, Any] | None = None,
    budget: RenderBudget | None = None,
) -> RenderOutcome:
    """Render ``content`` with ``values`` into IR messages.

    ``resolved_output_schema`` is what ``{{outputSchema}}`` renders: the output
    schema (standard) or the generated timeline rules and answer schema
    (transcript segmentation), already resolved by the service.
    """
    merged = validate_and_merge_values(content.variables, values)
    budget = budget or RenderBudget()
    messages_names = frozenset(v.name for v in content.variables if v.type.value == "messages")
    pieces = render_body(content.text_source, merged, budget=budget, messages_names=messages_names)

    is_transcript = (
        content.prompt_type == PromptType.SEGMENTATION
        and content.time_source == TimeSource.TRANSCRIPT_CUES
    )
    schema_text = (
        _transcript_block(content, resolved_output_schema)
        if is_transcript
        else render_output_schema(resolved_output_schema)
    )

    asm = _Assembler(content, merged)
    for piece in pieces:
        kind = piece.kind
        if kind == "text":
            asm.add_text(piece.value)
        elif kind == "role":
            asm.start_role(piece.value)
        elif kind in ("media", "voice"):
            asm.add_media(piece)
        elif kind == "messages":
            asm.add_messages(piece)
        elif kind == "cache":
            asm.add_cache()
        elif kind == "first_variable":
            asm.mark_first_variable()
        elif kind == "output_schema":
            asm.output_schema_placed = True
            budget.charge(schema_text)
            asm.add_text(schema_text)

    if is_transcript and not asm.output_schema_placed and schema_text:
        budget.charge(schema_text)
        asm.add_text("\n\n" + schema_text if asm.messages else schema_text)

    asm.attach_unplaced_media()
    asm.place_auto_cache()
    messages = asm.finish()

    if asm.cache_count > MAX_CACHE_MARKERS:
        asm.warnings.append(
            ValidationIssue(
                code="PROMPTS-032",
                message=(
                    f"{asm.cache_count} {{{{cache}}}} markers; only the first "
                    f"{MAX_CACHE_MARKERS} are used"
                ),
                field="body",
            )
        )

    tokens = sum(
        estimate_tokens(p.text) for m in messages for p in m.parts if isinstance(p, TextPart)
    )
    return RenderOutcome(
        ir=IntermediateRepresentation(messages=messages),
        estimated_tokens=tokens,
        warnings=asm.warnings,
        placed_media=asm.placed_media,
    )


def _transcript_block(content: PromptContent, answer_schema: dict[str, Any] | None) -> str:
    """The generated timeline rules plus the answer schema."""
    block = render_timelines(content.definitions)
    if answer_schema:
        block += "\n\n" + render_output_schema(answer_schema)
    return block

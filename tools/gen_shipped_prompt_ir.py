"""Drive every shipped prompt through the real renderer and report its IR shape.

Each prompt README records the shape the renderer produces, as
evidence that the body renders as intended (roles, parts, media placement, cache
boundaries), not as a guess from reading the YAML. Run it from the repository root:

    backend/.venv/bin/python tools/gen_shipped_prompt_ir.py            # print every shape
    backend/.venv/bin/python tools/gen_shipped_prompt_ir.py --check    # fail when a README is stale
    backend/.venv/bin/python tools/gen_shipped_prompt_ir.py --write    # rewrite the README blocks

Every variable gets a placeholder value of its type (media as an asset reference, a
list of one item, a transcript string); an output ``block`` reference is rendered with
a placeholder schema, since the Schema Service is not reachable offline. The shape is
written between ``<!-- ir-shape:begin -->`` / ``<!-- ir-shape:end -->`` markers in the
prompt's README (appended under a ``## Rendered shape`` heading when absent).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[1]
PROMPTS = REPO / "extensions" / "templates" / "resources" / "prompts"

sys.path.insert(0, str(REPO / "backend" / "src"))
sys.path.insert(0, str(REPO / "backend" / "src" / "prompts"))
sys.path.insert(0, str(REPO / "layers" / "shared-utilities" / "python"))
sys.path.insert(0, str(REPO / "infra"))

BEGIN = "<!-- ir-shape:begin -->"
END = "<!-- ir-shape:end -->"
HEADING = "## Rendered shape"


def _unmaintained() -> set[str]:
    path = REPO / "extensions" / "templates" / "unmaintained.yaml"
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return {n for n, kind in ((data or {}).get("resources") or {}).items() if kind == "prompt"}


def _newest(root: Path) -> Path:
    versions = [p for p in root.iterdir() if p.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+", p.name)]
    return max(versions, key=lambda p: tuple(int(x) for x in p.name.split(".")))


def _placeholder(variable: Any) -> Any:
    kind = variable.type.value
    count = getattr(variable, "count", None)
    many = bool(count and (count.max or 1) > 1)
    if kind in ("image", "video", "audio", "file"):
        ref = {"assetId": "asset-placeholder"}
        return [ref, ref] if many else ref
    if kind in ("voice", "character", "style"):
        return {"collectionId": "library-placeholder"}
    if kind == "number":
        return variable.default if variable.default is not None else 1
    if kind == "boolean":
        return variable.default if variable.default is not None else True
    if kind == "list":
        return variable.default if variable.default else ["item"]
    if kind == "object":
        return variable.default if variable.default else {"key": "value"}
    if kind == "messages":
        return [{"role": "user", "content": "earlier turn"}]
    return variable.default if variable.default not in (None, "") else f"<{variable.name}>"


def _values(variables: list[Any]) -> dict[str, Any]:
    """Placeholders, with a list variable's dotted children (`shots.frames`) folded
    into one synthetic item, so `{{#each}}` loops and nested `{{media}}` render."""
    by_name = {v.name: v for v in variables}
    out: dict[str, Any] = {}
    for v in variables:
        if "." in v.name:
            continue
        children = [c for c in variables if c.name.startswith(v.name + ".")]
        if v.type.value == "list" and children:
            item: dict[str, Any] = {}
            for c in children:
                leaf = c.name[len(v.name) + 1 :]
                item[leaf] = _placeholder(c)
            out[v.name] = [item, item]
        else:
            out[v.name] = _placeholder(v)
    return out


def _shape(content: Any) -> list[str]:
    from domain.models import PromptType
    from domain.renderer import render
    from domain.segment_binding import derive_segment_json_schema
    from domain.segmentation import derive_transcript_json_schema, is_transcript_contract

    values = _values(content.variables)
    schema: dict[str, Any] | None = None
    schema_note = "no output schema"
    if content.prompt_type == PromptType.SEGMENTATION and content.definitions:
        schema = (
            derive_transcript_json_schema(content.definitions)
            if is_transcript_contract(content)
            else derive_segment_json_schema(content.definitions)
        )
        schema_note = "schema derived from the definitions"
    elif content.output is not None:
        if content.output.schema_ref is not None:
            schema = {"type": "object", "x-placeholder": "Schema Service block"}
            schema_note = (
                f"output schema from Schema block `{content.output.schema_ref.block_id}` "
                f"major {content.output.schema_ref.major} (placeholder here)"
            )
        else:
            schema = content.output.json_schema
            schema_note = "inline output schema"
    outcome = render(content, values=values, resolved_output_schema=schema)

    if content.prompt_type == PromptType.SEGMENTATION and not outcome.ir.messages:
        defs = content.definitions
        fields = sum(len(d.fields) for d in defs)
        return [
            f"No IR messages: a video-model segmentation prompt has no body. The Models service "
            f"sends the compiled `SegmentationBlock` instead — time source "
            f"`{content.time_source.value}`, {len(defs)} definition(s) "
            f"({', '.join(d.id for d in defs)}) with {fields} field(s) in all; {schema_note}."
        ]

    lines = []
    total_text = total_media = total_cache = 0
    for i, message in enumerate(outcome.ir.messages, 1):
        texts = [p for p in message.parts if p.type == "text"]
        media = [p for p in message.parts if p.type != "text"]
        cache = sum(1 for p in texts if p.cache_boundary)
        chars = sum(len(p.text) for p in texts)
        total_text += len(texts)
        total_media += len(media)
        total_cache += cache
        detail = f"{len(texts)} text part(s), {chars} chars"
        if media:
            kinds = ", ".join(
                f"{p.type}:{p.name}" + (f"/{p.purpose.value}" if p.purpose else "") for p in media
            )
            detail += f"; {len(media)} media part(s) ({kinds})"
        if cache:
            detail += f"; {cache} cache boundary"
        lines.append(f"- message {i} `{message.role}`: {detail}")
    summary = (
        f"{len(outcome.ir.messages)} message(s), {total_text} text part(s), "
        f"{total_media} media part(s), {total_cache} cache boundar{'y' if total_cache == 1 else 'ies'}; "
        f"~{outcome.estimated_tokens} estimated tokens with placeholder values; {schema_note}."
    )
    placed = sorted(outcome.placed_media)
    media_vars = sorted(
        v.name
        for v in content.variables
        if v.type.value in ("image", "video", "audio", "file", "voice", "character", "style")
    )
    attached = sorted(set(media_vars) - set(placed))
    if media_vars:
        summary += f" Media placed by the body: {placed or 'none'}; attached by purpose: {attached or 'none'}."
    if outcome.warnings:
        summary += " Render warnings: " + "; ".join(w.message for w in outcome.warnings) + "."
    return [summary, *lines]


def build() -> dict[str, tuple[str, list[str]]]:
    from api.models import CreatePromptRequest
    from domain.models import PromptContent

    out: dict[str, tuple[str, list[str]]] = {}
    skip = _unmaintained()
    for prompt_dir in sorted(p for p in PROMPTS.iterdir() if p.is_dir() and p.name not in skip):
        newest = _newest(prompt_dir)
        body = yaml.safe_load((newest / "body.yaml").read_text())
        manifest = yaml.safe_load((newest / "manifest.yaml").read_text())
        request = CreatePromptRequest.model_validate({"name": manifest["metadata"]["name"], **body})
        content = PromptContent.model_validate(
            {**request.draft.to_domain(), "prompt_type": request.prompt_type}
        )
        out[prompt_dir.name] = (newest.name, _shape(content))
    return out


def _block(version: str, lines: list[str]) -> str:
    body = "\n".join(lines)
    return (
        f"{BEGIN}\nVersion {version}, driven through `domain.renderer.render` by "
        f"`tools/gen_shipped_prompt_ir.py` with placeholder values:\n\n{body}\n{END}"
    )


def _apply(readme: Path, block: str) -> str:
    text = readme.read_text() if readme.is_file() else f"# {readme.parent.name}\n"
    if BEGIN in text and END in text:
        start = text.index(BEGIN)
        end = text.index(END) + len(END)
        return text[:start] + block + text[end:]
    if not text.endswith("\n"):
        text += "\n"
    return f"{text}\n{HEADING}\n\n{block}\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    write = "--write" in argv
    stale: list[str] = []
    for slug, (version, lines) in build().items():
        readme = PROMPTS / slug / "README.md"
        block = _block(version, lines)
        if write:
            readme.write_text(_apply(readme, block))
        elif check:
            current = readme.read_text() if readme.is_file() else ""
            if block not in current:
                stale.append(slug)
        else:
            print(f"== {slug} {version}")
            print("\n".join(lines))
    if stale:
        print(
            "stale IR shape in README: "
            + ", ".join(stale)
            + " — run tools/gen_shipped_prompt_ir.py --write",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

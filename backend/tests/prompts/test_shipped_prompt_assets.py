"""Validate every shipped standalone prompt under ``extensions/templates/resources/prompts``.

These are the prompts the platform ships — hydrated at deploy or imported on demand —
and they land in a tenant through the Templates Service's ``prompts`` destination:
``POST /prompts`` with the body's ``draft``, then ``POST /prompts/{id}/versions`` to
publish. A malformed asset therefore fails inside a hydration import or a user's
import job, which is the worst place to find out. So this suite runs each asset
through exactly what the service runs it through — the API request model (so the
camelCase authoring is checked against the real contract), the domain validators,
and a real render — plus the properties a validator cannot see:

* every ``{{ref:…}}`` the body carries must be one the import can substitute, so it
  is rebound here to a fake runtime id before validation, exactly as an import does;
  an unsubstituted one is a publish-blocking ``PROMPTS-025``;
* an authored ``slug`` must equal the resource id, because a pipeline template binds
  the prompt by that slug and the two files are one decision;
* every required slot has to be satisfiable from a node's ``slots`` map — checked for
  the pipeline templates that bind these prompts by slug, which is the whole contract
  between a template's node config and its shipped prompt;
* an image prompt must reach the model through an ``image_ref`` segment, because the
  Models Service ignores ``input.messages`` when a prompt is compiled.

"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from api.models import CreatePromptRequest
from domain.compiler import validate_segment_bodies
from domain.models import Draft, PromptContent, SegmentContentType
from domain.naming import slugify
from domain.renderer import render
from domain.validation import (
    derive_capability_requirements,
    find_unsubstituted_refs,
    validate_output_contract,
    validate_output_contract_segments,
    validate_segments,
    validate_slots,
    validate_template_variables,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO_ROOT / "extensions" / "templates" / "resources"
_PROMPTS = _RESOURCES / "prompts"
_PIPELINES = _RESOURCES / "pipelines"

_REF = re.compile(r"\{\{\s*ref:([^}\s]+)\s*\}\}")


def _shipped_prompts() -> list[tuple[str, str]]:
    found = []
    for manifest in sorted(_PROMPTS.glob("*/*/manifest.yaml")):
        found.append((manifest.parent.parent.name, manifest.parent.name))
    assert found, "no shipped prompts found — the resources/prompts tree moved?"
    return found


SHIPPED = _shipped_prompts()
IDS = [f"{rid}@{ver}" for rid, ver in SHIPPED]


def _templates_decoder():
    """``decode_resource_body`` from the templates domain, loaded by file path.

    The prompts suite runs with ``backend/src/prompts`` on ``sys.path`` (one domain
    per process — the templates package's ``domain`` would shadow this one), so the
    module is loaded directly rather than imported. It is the ONE decoder the
    publisher, import task and update planner use, which is the point: a body this
    test accepts is a body the import will decode identically.
    """
    import importlib
    import sys

    # manifests.py imports its own ``domain`` package (errors, semver), so it is imported
    # with the templates source first on sys.path and this suite's ``domain`` set aside,
    # then everything is put back.
    src = str(_REPO_ROOT / "backend" / "src" / "templates")
    evicted = {k: sys.modules.pop(k) for k in list(sys.modules) if k.split(".")[0] == "domain"}
    sys.path.insert(0, src)
    try:
        return importlib.import_module("domain.manifests").decode_resource_body
    finally:
        sys.path.remove(src)
        for k in [k for k in sys.modules if k.split(".")[0] == "domain"]:
            del sys.modules[k]
        sys.modules.update(evicted)


_decode_resource_body = _templates_decoder()


def _load(resource_id: str, version: str) -> tuple[dict[str, Any], dict[str, Any]]:
    folder = _PROMPTS / resource_id / version
    manifest = yaml.safe_load((folder / "manifest.yaml").read_text())
    body = manifest["spec"]["body"]
    decoded = _decode_resource_body((folder / body["path"]).read_bytes(), body["content_type"])
    assert isinstance(decoded, dict), f"{resource_id}@{version}: body is not a mapping"
    return manifest, decoded


def _rebind_refs(body: dict[str, Any]) -> dict[str, Any]:
    """What the import engine does before the create: every ``{{ref:x}}`` → a runtime id."""
    text = json.dumps(body)
    text = _REF.sub(lambda m: "01REF" + re.sub(r"[^A-Z0-9]", "", m.group(1).upper())[:20], text)
    return json.loads(text)


def _as_domain_content(body: dict[str, Any], manifest: dict[str, Any]) -> tuple[PromptContent, str]:
    """Run the body through the real API contract, then into the domain shape."""
    request = CreatePromptRequest.model_validate({"name": manifest["metadata"]["name"], **body})
    assert request.draft is not None, "a shipped prompt must carry a draft"
    content = request.draft.model_dump(exclude_unset=True)
    draft = Draft.model_validate({**content, "prompt_id": "01TEST", "tenant_id": "t"})
    return draft, request.slug or ""


def _seed_like_the_service(draft: PromptContent) -> None:
    validate_segments(draft.segments)
    validate_slots(draft.slots)
    validate_template_variables(draft.template_variables, draft.slots)
    validate_output_contract(draft.output_contract)
    validate_output_contract_segments(draft)
    derive_capability_requirements(draft)


def _required_slot_values(draft: PromptContent) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for slot in draft.slots:
        if slot.required or slot.default is None:
            values[slot.name] = (
                42
                if slot.type.value == "number"
                else True
                if slot.type.value == "boolean"
                # Render validates a slot's value against its declared type, so an object
                # or array slot given "sample" is refused before anything renders — the
                # shot-window prompts declare `frames` and `labels` as objects.
                else {}
                if slot.type.value == "object"
                else []
                if slot.type.value == "array"
                else "https://example.com/x.png"
                if "url" in slot.name
                else "sample"
            )
    return values


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_asset_is_a_valid_create_request(resource_id: str, version: str) -> None:
    """The body is exactly what ``POST /prompts`` accepts — no more, no less."""
    manifest, body = _load(resource_id, version)
    assert manifest["metadata"]["kind"] == "prompt"
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    assert draft.segments, f"{resource_id}: a prompt with no segments renders nothing"


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_asset_passes_the_publish_validators(resource_id: str, version: str) -> None:
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    _seed_like_the_service(draft)
    assert find_unsubstituted_refs(draft) == []


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_every_ref_is_rebound_by_import(resource_id: str, version: str) -> None:
    """A ``{{ref:…}}`` left after substitution is a publish-blocking PROMPTS-025;
    the only refs a body may carry are ones the import substitutes."""
    manifest, body = _load(resource_id, version)
    raw_draft, _ = _as_domain_content(body, manifest)
    rebound_draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    assert find_unsubstituted_refs(rebound_draft) == []
    # And the raw asset's refs — if any — are all of the ref: form, never a bare id
    # pretending to be one.
    for _, placeholder in find_unsubstituted_refs(raw_draft):
        assert _REF.fullmatch(placeholder), placeholder


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_asset_renders_with_required_slots_supplied(resource_id: str, version: str) -> None:
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    outcome = render(
        draft,
        slot_values=_required_slot_values(draft),
        resolved_schemas={
            ref.block_id: {"type": "object"}
            for seg in draft.segments
            if (ref := seg.schema_ref) is not None
        }
        or None,
    )
    assert outcome.ir.messages, f"{resource_id}: rendered to no messages"


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_authored_slug_matches_the_resource_id(resource_id: str, version: str) -> None:
    """A pipeline template binds the prompt by slug. If the body authors one, it
    must be the resource id — one name, two files, one decision."""
    manifest, body = _load(resource_id, version)
    _, slug = _as_domain_content(_rebind_refs(body), manifest)
    if slug:
        assert slug == resource_id, f"{resource_id}: body authors slug {slug!r}"


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_image_prompts_carry_the_image_as_a_segment(resource_id: str, version: str) -> None:
    """The Models Service ignores ``input.messages`` when a prompt is compiled, so a
    vision prompt with no media segment never sees its image."""
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    if "image" not in {m.value for m in draft.modality_io.input}:
        return
    media = [s for s in draft.segments if s.content_type == SegmentContentType.IMAGE_REF]
    assert media, f"{resource_id}: declares image input but has no image_ref segment"
    # Either authoring convention, and both must be slot-driven, not a literal URL.
    for seg in media:
        source = seg.media_url or seg.template_body
        assert "{{" in (source or ""), f"{resource_id}: image segment has no slot"


#: Published releases are immutable, so a release that cannot publish stays in the
#: tree once superseded. Each entry must NOT be its prompt's newest release — the
#: newest is what hydration and an install publish.
_UNPUBLISHABLE_SUPERSEDED: set[tuple[str, str]] = set()


def _newest(resource_id: str) -> str:
    return max(
        (v for rid, v in SHIPPED if rid == resource_id),
        key=lambda v: tuple(int(p) for p in v.split(".")),
    )


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_segment_bodies_reference_only_declared_slots(resource_id: str, version: str) -> None:
    """Publish compiles every text-bearing segment body (and media URL) against the
    declared slots and refuses a reference to an undeclared one (PROMPTS-006,
    ``PromptService.validate_content``). None of the request or seed validators
    above run that check, which is how a prompt that could never publish shipped."""
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    bodies = {
        seg.segment_id or f"segment@{seg.order}": seg.template_body
        for seg in draft.ordered_segments()
        if seg.content_type not in (SegmentContentType.JSON_SCHEMA, SegmentContentType.ENTITY_REF)
    }
    for seg in draft.ordered_segments():
        if seg.media_url:
            bodies[f"{seg.segment_id or f'segment@{seg.order}'}.mediaUrl"] = seg.media_url
    result = validate_segment_bodies(bodies, {slot.name for slot in draft.slots})
    errors = [e.message for e in result.errors]

    if (resource_id, version) in _UNPUBLISHABLE_SUPERSEDED:
        assert errors, f"{resource_id}@{version} publishes now; drop it from the list"
        assert version != _newest(resource_id), f"{resource_id}: newest release cannot publish"
        return
    assert not errors, f"{resource_id}@{version} cannot publish: {errors}"


def _node_output_keys(node_type: str, version: str, handle: str) -> set[str] | None:
    """Top-level keys a node's output handle declares, or None when it declares none."""
    manifest_path = _REPO_ROOT / "extensions" / "nodes" / node_type / version / "node-manifest.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text())
    for output in (manifest.get("connections") or {}).get("outputs") or []:
        if output.get("name") == handle and output.get("output_schema"):
            return {
                str(field["path"]).split(".")[0].split("[")[0] for field in output["output_schema"]
            }
    return None


def _passthrough_keys(pipeline: dict[str, Any], instance_id: str) -> set[str] | None:
    """What an analyze-* node with an EMPTY ``slots`` map hands the prompt.

    The node then passes its primary upstream payload through wholesale as the slot
    values, so the slots that can fill are exactly the upstream handle's output keys.
    """
    nodes = {n.get("instanceId"): n for n in pipeline.get("nodes", [])}
    keys: set[str] = set()
    found = False
    for edge in pipeline.get("edges", []):
        if edge.get("target") != instance_id:
            continue
        source = nodes.get(edge.get("source")) or {}
        declared = _node_output_keys(
            str(source.get("nodeType")), str(source.get("version")), str(edge.get("sourceHandle"))
        )
        if declared is not None:
            keys |= declared
            found = True
    return keys if found else None


def _slug_bindings() -> list[tuple[str, str, str, dict[str, Any], set[str] | None]]:
    """(pipeline_id, version, prompt_slug, node_slots, passthrough_keys) per slug binding."""
    shipped = {rid for rid, _ in SHIPPED}
    out = []
    for body_path in sorted(_PIPELINES.glob("*/*/body.json")):
        pipeline = json.loads(body_path.read_text())
        for node in pipeline.get("nodes", []):
            cfg = node.get("configuration") or {}
            prompt = cfg.get("prompt") or {}
            ref = prompt.get("promptId") or prompt.get("slug")
            if ref in shipped:
                node_slots = cfg.get("slots") or {}
                out.append(
                    (
                        body_path.parent.parent.name,
                        body_path.parent.name,
                        ref,
                        node_slots,
                        None
                        if node_slots
                        else _passthrough_keys(pipeline, str(node.get("instanceId"))),
                    )
                )
    return out


SLUG_BINDINGS = _slug_bindings()


def test_at_least_one_pipeline_template_binds_a_shipped_prompt_by_slug() -> None:
    assert SLUG_BINDINGS, "no pipeline template binds a shipped prompt by slug"


@pytest.mark.parametrize(
    ("pipeline_id", "version", "slug", "node_slots", "passthrough"),
    SLUG_BINDINGS,
    ids=[f"{p}@{v}->{s}" for p, v, s, _, _ in SLUG_BINDINGS],
)
def test_template_node_slots_match_the_prompt_declaration(
    pipeline_id: str,
    version: str,
    slug: str,
    node_slots: dict[str, Any],
    passthrough: set[str] | None,
) -> None:
    """Every slot the node fills must be one the prompt declares, and every slot the
    prompt REQUIRES must be filled. A rename on either side otherwise degrades to an
    empty render rather than an error.

    Required means MAPPED: the Pipelines service judges a binding by the ``slots``
    map's keys alone (PIPE_020), so a passthrough cannot satisfy a required slot.
    What a passthrough CAN do is fill an optional one — so with an EMPTY map, every
    declared slot must be a key the upstream handle declares, or it never fills."""
    latest = _newest(slug)
    manifest, body = _load(slug, latest)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    declared = {s.name for s in draft.slots}
    required = {s.name for s in draft.slots if s.required and s.default is None}

    unknown = set(node_slots) - declared
    assert not unknown, f"{pipeline_id}@{version} fills slots {slug} does not declare: {unknown}"
    # Node-supplied slots (e.g. analyze-image's ``imageSlot``) are filled by the node
    # itself, so only slots the prompt marks user/tool-bound AND required must be mapped.
    missing = {name for name in required if name not in node_slots and not name.endswith("_url")}
    assert not missing, f"{pipeline_id}@{version} leaves required slots unfilled: {missing}"

    if not node_slots and passthrough is not None:
        unfilled = {name for name in declared if not name.endswith("_url")} - passthrough
        assert not unfilled, (
            f"{pipeline_id}@{version} passes its upstream payload through to {slug}, which "
            f"never carries {sorted(unfilled)} (upstream keys: {sorted(passthrough)})"
        )


@pytest.mark.parametrize(
    ("pipeline_id", "version", "slug", "node_slots", "passthrough"),
    SLUG_BINDINGS,
    ids=[f"{p}@{v}->{s}" for p, v, s, _, _ in SLUG_BINDINGS],
)
def test_slug_binding_names_the_slug_the_install_creates(
    pipeline_id: str,
    version: str,
    slug: str,
    node_slots: dict[str, Any],
    passthrough: set[str] | None,
) -> None:
    """A literal ``promptId`` is resolved as a slug at run time, and the prompt
    gets that slug only if its body AUTHORS it — otherwise create derives one from
    the name, and a resource id that differs from the slugified name binds nothing."""
    manifest, body = _load(slug, _newest(slug))
    _, authored = _as_domain_content(_rebind_refs(body), manifest)
    created = authored or slugify(manifest["metadata"]["name"])
    assert created == slug, (
        f"{pipeline_id}@{version} binds prompt {slug!r}, but installing it creates slug "
        f"{created!r}; author `slug: {slug}` in its body"
    )


def test_no_prompt_json_sidecars_remain() -> None:
    """Prompts ship as standalone resources under ``resources/prompts``; a sidecar
    beside a pipeline would need a seeder nothing runs any more."""
    sidecars = sorted(_PIPELINES.glob("*/*/prompt.json"))
    assert sidecars == [], [str(p.relative_to(_REPO_ROOT)) for p in sidecars]


#: A hand-written JSON shape in prose: an indented `"key":` line inside a text
#: segment. The shape belongs on the output contract, rendered in via an
#: ``output_contract`` segment, so the model reads exactly what the response is
#: validated against and the two cannot drift.
_PROSE_JSON_LINE = re.compile(r'^\s{2,}"[a-zA-Z_][a-zA-Z0-9_]*":', re.M)


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_json_shapes_live_on_the_contract_not_in_prose(resource_id: str, version: str) -> None:
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    for seg in draft.segments:
        if seg.content_type != SegmentContentType.TEXT:
            continue
        hits = _PROSE_JSON_LINE.findall(seg.template_body or "")
        assert not hits, (
            f"{resource_id} segment {seg.segment_id!r} spells a JSON shape in prose "
            f"({hits[:3]}); put it on outputContract and add an output_contract segment"
        )


#: JSON-output prompts that declare no output contract on purpose, with the reason. Each
#: entry must still have no contract and still carry its schema in a ``json_schema``
#: segment, so an entry that stops needing the exemption fails rather than lingering.
JSON_WITHOUT_CONTRACT_EXEMPTIONS: dict[tuple[str, str], str] = {
    ("entity-web-classification-prompt", "1.0.0"): (
        "Design section 20.12: under a native_structured_output contract Claude 5.x on Bedrock "
        "decoded in the stored (alphabetical) key order and answered with placeholder verdicts; "
        "the other enforcement modes append a trailing system message Bedrock refuses or force "
        "a tool Claude refuses while thinking. The schema rides in a system json_schema segment "
        "and classify-entities-web checks the answer."
    ),
}


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_json_output_declares_a_contract(resource_id: str, version: str) -> None:
    """A prompt that says it produces JSON must say WHICH JSON — that is what the
    Models Service enforces and what capability derivation reads."""
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    if (resource_id, version) in JSON_WITHOUT_CONTRACT_EXEMPTIONS:
        assert JSON_WITHOUT_CONTRACT_EXEMPTIONS[(resource_id, version)].strip()
        assert "json" in {m.value for m in draft.modality_io.output}, resource_id
        assert draft.output_contract is None, f"{resource_id}: exemption no longer needed"
        assert any(s.content_type == SegmentContentType.JSON_SCHEMA for s in draft.segments), (
            f"{resource_id}: exempt from a contract but carries no json_schema segment"
        )
        return
    if "json" in {m.value for m in draft.modality_io.output}:
        assert draft.output_contract is not None, f"{resource_id}: json output, no contract"
        contract = draft.output_contract
        # A schema-bound segment contract names its blocks instead; publish derives the
        # jsonSchema from them (domain/segment_binding.py).
        all_bound = bool(contract.segment_definitions) and all(
            d.schema_binding is not None for d in contract.segment_definitions
        )
        # A transcript-cues contract generates its answer schema from its definitions.
        transcript = contract.time_source == "transcript_cues"
        assert contract.json_schema or contract.schema_ref or all_bound or transcript


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_output_contract_segments_render_the_contract(resource_id: str, version: str) -> None:
    manifest, body = _load(resource_id, version)
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    asks = [s for s in draft.segments if s.content_type == SegmentContentType.OUTPUT_CONTRACT]
    if not asks:
        return
    contract = draft.output_contract
    assert contract is not None
    resolved = None
    if contract.schema_ref is not None:
        resolved = {
            f"{contract.schema_ref.block_id}/{contract.schema_ref.major}": {
                "type": "object",
                "properties": {"marker": {"type": "string"}},
            }
        }
    outcome = render(draft, slot_values=_required_slot_values(draft), resolved_schemas=resolved)
    texts = "\n".join(p.text or "" for m in outcome.ir.messages for p in m.parts)
    if contract.time_source == "transcript_cues":
        # The generated timelines, not a schema dump: every definition and the cue rule.
        assert "copied exactly from the start_time of a cue" in texts, resource_id
        for definition in contract.segment_definitions:
            assert f"## {definition.name}" in texts, (resource_id, definition.name)
        return
    assert '"type": "object"' in texts, f"{resource_id}: contract not rendered into the prompt"
    if contract.json_schema:
        first_key = next(iter(contract.json_schema.get("properties", {})), None)
        if first_key:
            assert f'"{first_key}"' in texts


@pytest.mark.parametrize(("resource_id", "version"), SHIPPED, ids=IDS)
def test_prompt_bodies_are_authored_as_yaml(resource_id: str, version: str) -> None:
    """Prompts are authored as ``application/yaml`` so long segment bodies are
    block scalars a reviewer can read, not JSON strings full of ``\\n``. The
    decoder guarantees the structure is what the equivalent JSON would yield."""
    manifest, _ = _load(resource_id, version)
    body = manifest["spec"]["body"]
    assert body["content_type"] == "application/yaml", f"{resource_id}: {body['content_type']}"
    assert body["path"].endswith(".yaml")


def test_speaker_name_extraction_renders_transcribe_audio_cues() -> None:
    """The voice-identity pipeline hands this prompt transcribe-audio's payload as-is
    (empty ``slots`` map), so the cue list must render from the node's own items:
    one line per cue with its timebase, its speaker tag and its text."""
    slug = "speaker-name-extraction-prompt"
    manifest, body = _load(slug, _newest(slug))
    draft, _ = _as_domain_content(_rebind_refs(body), manifest)
    payload = {
        "text": "I'm Sandra Chen. Thanks, Sandra.",
        "segments": [
            {
                "timeRange": {
                    "start_time": {"value": 2.5, "rate": 1},
                    "duration": {"value": 1.5, "rate": 1},
                },
                "payload": {"label": "I'm Sandra Chen.", "speaker": "speaker_0"},
            },
            {
                "timeRange": {
                    "start_time": {"value": 4000, "rate": 1000},
                    "duration": {"value": 900, "rate": 1000},
                },
                "payload": {"label": "Thanks, Sandra."},
            },
        ],
    }
    outcome = render(draft, slot_values=payload, resolved_schemas=None)
    texts = "\n".join(p.text or "" for m in outcome.ir.messages for p in m.parts)
    assert "[start=2.5/1] speaker_0: I'm Sandra Chen.\n" in texts
    assert "[start=4000/1000] unlabelled: Thanks, Sandra.\n" in texts
    assert "{{" not in texts


_CLAIMS_REQUIRED = re.compile(r"\b(?:is|are) required\b", re.IGNORECASE)


@pytest.mark.parametrize(
    "resource_id", sorted({rid for rid, _ in SHIPPED}), ids=sorted({rid for rid, _ in SHIPPED})
)
def test_an_optional_slot_is_not_described_as_required(resource_id: str) -> None:
    """A slot's description is what an author reads when mapping it, so it must agree with
    ``required``. content-routing-first-pass-prompt said "Frames 1-4 are required" on sixteen
    ``required: false`` slots, which a static or short video leaves unset."""
    _, body = _load(resource_id, _newest(resource_id))
    wrong = [
        slot["name"]
        for slot in (body.get("draft") or body).get("slots") or []
        if not slot.get("required") and _CLAIMS_REQUIRED.search(slot.get("description") or "")
    ]
    assert not wrong, f"{resource_id}: optional slots described as required: {wrong}"

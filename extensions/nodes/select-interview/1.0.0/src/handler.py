"""Select Interview node handler (1.0.0) — pick one item out of an analysis list.

Takes the JSON an LLM node produced (``analyze-text``'s ``analysis``) and
narrows it to ONE interview chosen **by position** (1-based), flattening that
interview's fields — plus its participants / topics / named entities under
**indexed keys** — so the entity nodes can address each value with a plain
dot-path (``nameSourcePath`` / ``sourcePath`` / ``targetIdSourcePath``).

Why this node exists. Two concrete gaps make the entity chain un-wireable
without it:

* **The analysis is a JSON *string*.** ``analyze-text`` returns the model's
  answer verbatim in ``output.analysis``, so nothing downstream can walk into
  it with a dot-path. This node parses it (tolerating a ```` ```json ```` fence).
* **There is no data-driven fan-out.** The pipeline's Map state is a V1.0 stub
  whose ItemProcessor is a ``Pass``, and every entity node acts on ONE value per
  execution. So an array of interviews cannot be iterated; selecting one
  explicitly is what makes the graph writable today — and keeps the wiring
  identical for a future batch node.

Two details that matter for entity de-duplication:

* ``external_id`` is **deterministic** (``interview:{asset_id}:{start_time}``),
  so ``find-match-entity`` matches an existing interview on re-runs and the
  pipeline UPDATES instead of duplicating.
* The model writes the **string** ``"null"`` for an unnamed host or a missing
  affiliation. Those are normalized to ``""`` here, so a pipeline can branch on
  emptiness instead of creating a person literally named "null".
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..", "..", "..", "..", "..",
    "layers", "node-middleware-python", "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: ``{token}`` placeholder in a ``nameTemplate`` — resolved per selection.
_NAME_TOKEN = re.compile(r"\{([a-zA-Z0-9_]+)\}")

#: Values a model emits for "absent" that must not become entity names.
_NULLISH = {"", "null", "none", "n/a", "na", "unknown", "-"}


def _clean(value: Any) -> str:
    """Normalize a model-emitted scalar, mapping null-ish markers to ``""``."""
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    return "" if text.casefold() in _NULLISH else text


def _dig(obj: Any, path: str) -> Any:
    """Follow a dot-path into nested dicts. Empty path returns obj unchanged."""
    if not path:
        return obj
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _strip_fence(text: str) -> str:
    """Strip a ```` ```json ``` ```` fence a model may wrap its answer in."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    parts = stripped.split("```")
    if len(parts) < 2:
        return stripped
    body = parts[1]
    if body.lstrip().lower().startswith("json"):
        body = body.lstrip()[4:]
    return body.strip()


def _parse_maybe_json(value: Any) -> Any:
    """Return ``value`` parsed when it is a JSON string, else unchanged."""
    if not isinstance(value, str):
        return value
    text = _strip_fence(value)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        msg = (
            "select-interview: the source value is a string but not valid JSON "
            f"({exc.msg} at position {exc.pos}). The upstream model answer may "
            "have been truncated — raise the LLM node's max output tokens."
        )
        raise ValueError(msg) from exc


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the asset id from config, then the upstream payload."""
    asset_id = _clean(config.get("assetId"))
    if asset_id:
        return asset_id
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    return _clean(
        data.get("asset_id")
        or data.get("assetId")
        or detail.get("asset_id")
        or detail.get("assetId")
    )


def _string_list(value: Any) -> list[str]:
    """Coerce a value to a list of cleaned, non-empty strings."""
    if not isinstance(value, list):
        return []
    return [c for c in (_clean(v) for v in value) if c]


def _participants(value: Any) -> list[dict[str, str]]:
    """Normalize the participants array (null-ish name/affiliation → ``""``)."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        out.append(
            {
                "name": _clean(raw.get("name")),
                "role": _clean(raw.get("role")),
                "speaker_id": _clean(raw.get("speaker_id")),
                "affiliation": _clean(raw.get("affiliation")),
            }
        )
    return out


def _render_name(template: str, tokens: dict[str, str]) -> str:
    """Compose the entity name from a ``{token}`` template (unknown → ``""``)."""

    def _repl(match: re.Match[str]) -> str:
        return tokens.get(match.group(1), "")

    return _NAME_TOKEN.sub(_repl, template).strip()


def _select(records: list[Any], index: int) -> dict[str, Any]:
    """Return the 1-based ``index`` record, with a count-aware error message."""
    total = len(records)
    if index < 1 or index > total:
        msg = (
            f"select-interview: index {index} is out of range — the list holds "
            f"{total} item(s), so choose 1..{total}."
        )
        raise ValueError(msg)
    record = records[index - 1]
    if not isinstance(record, dict):
        msg = f"select-interview: item at index {index} is not an object."
        raise ValueError(msg)
    return record


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Select one interview by position and flatten it for the entity nodes."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    # An explicitly BLANK path is meaningful ("the value here is already the
    # analysis / the array"), so only a missing key falls back to the default.
    raw_source_path = config.get("sourcePath")
    source_path = ("analysis" if raw_source_path is None else str(raw_source_path)).strip()
    raw_list_path = config.get("listPath")
    list_path = ("interviews" if raw_list_path is None else str(raw_list_path)).strip()
    name_template = str(
        config.get("nameTemplate") or "Interview {index} — {start_time}"
    ).strip()
    fail_on_missing = bool(config.get("failOnMissing", True))

    try:
        index = int(config.get("index", 1))
    except (TypeError, ValueError):
        index = 1

    asset_id = _resolve_asset_id(config, data)

    document = _parse_maybe_json(_dig(data, source_path))
    records = _dig(document, list_path) if list_path else document

    if not isinstance(records, list) or not records:
        reason = (
            f"no list at sourcePath {source_path!r} / listPath {list_path!r} "
            "(the upstream analysis shape does not match)"
        )
        if fail_on_missing:
            raise ValueError(f"select-interview: {reason}.")
        return NodeOutput(
            data={
                "selected": False,
                "interview_count": 0,
                "asset_id": asset_id,
                "skipped_reason": reason,
            },
            status="skipped",
        )

    interview = _select(records, index)

    start_time = _clean(interview.get("start_time"))
    end_time = _clean(interview.get("end_time"))
    topics = _string_list(interview.get("topics"))
    key_points = _string_list(interview.get("key_points"))
    named_entities = _string_list(interview.get("named_entities"))
    participants = _participants(interview.get("participants"))

    name = _render_name(
        name_template,
        {
            "index": str(index),
            "start_time": start_time,
            "end_time": end_time,
            "conversation_type": _clean(interview.get("conversation_type")),
            "asset_id": asset_id,
            "first_topic": topics[0] if topics else "",
            "topic_1": topics[0] if topics else "",
        },
    )

    # Deterministic identity: lets find-match-entity match an existing interview
    # on a re-run (update instead of duplicate).
    external_id = f"interview:{asset_id}:{start_time}" if asset_id else ""
    if not external_id:
        # Say so loudly: an empty external_id silently costs de-duplication, and
        # the upstream payload here is the LLM node's answer (no asset_id in it),
        # so the fallback cannot rescue a blank 'assetId'.
        log.warning(
            "select-interview: no asset id resolved — external_id and "
            "source_asset_id will be EMPTY, so this interview cannot be "
            "de-duplicated on a re-run. Set the node's 'assetId' to the "
            "trigger reference (e.g. {{nodes.<trigger alias>.output.asset_id}}).",
            extra={
                "configured_asset_id": config.get("assetId"),
                "upstream_keys": sorted(data.keys()),
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
            },
        )

    core: dict[str, Any] = {
        "name": name,
        "start_time": start_time,
        "end_time": end_time,
        "conversation_type": _clean(interview.get("conversation_type")),
        "sentiment": _clean(interview.get("sentiment")),
        "tone": _clean(interview.get("tone")),
        "external_id": external_id,
        "source_asset_id": asset_id,
    }

    out: dict[str, Any] = {
        "selected": True,
        "index": index,
        "interview_count": len(records),
        "asset_id": asset_id,
        # Nested block (dot-path: interview.start_time, …) …
        "interview": {**core, "topics": topics, "key_points": key_points},
        # … plus the same scalars top-level for shorter dot-paths.
        **core,
        "topics": topics,
        "key_points": key_points,
        "named_entities": named_entities,
        "participants": participants,
        "participant_count": len(participants),
        "topic_count": len(topics),
        "named_entity_count": len(named_entities),
        "raw": interview,
    }

    # Indexed keys so several manually-wired entity chains can each address one
    # participant / topic / named entity from a SINGLE select-interview node.
    for i, participant in enumerate(participants, start=1):
        out[f"participant_{i}"] = participant
        out[f"participant_{i}_name"] = participant["name"]
    for i, topic in enumerate(topics, start=1):
        out[f"topic_{i}"] = topic
    for i, entity_name in enumerate(named_entities, start=1):
        out[f"named_entity_{i}"] = entity_name

    log.info(
        "select-interview: selected interview",
        extra={
            "index": index,
            "interview_count": len(records),
            "participant_count": len(participants),
            "topic_count": len(topics),
            "named_entity_count": len(named_entities),
            "asset_id": asset_id,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(data=out)

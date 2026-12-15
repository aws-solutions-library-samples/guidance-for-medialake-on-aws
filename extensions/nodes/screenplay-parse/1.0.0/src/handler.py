"""screenplay-parse pipeline node — a script document into the narrative graph.

Reads a screenplay (Fountain, or Final Draft FDX) and:

* writes its **narrative graph** through the Entity Service's OMC-JSON import — one
  ``narrative-scene`` per scene (heading as written, INT/EXT and time of day, synopsis),
  one ``character`` per speaking role, one ``narrative-location`` per story place, the
  ``features-character`` and ``set-in`` links between them, and ``part-of-production``
  to the feature or episode when one is named. Idempotent: identities derive from the
  production and the script's own scene numbers, so a revised draft converges;
* stages the parsed **screenplay** (every scene's dialogue in order, plus the entity id
  each scene landed on) as an execution artifact, which ``script-align`` reads to place
  the scenes on a cut's timeline.

``import_mode``: ``write`` (default) imports; ``dry_run`` asks the import what it WOULD
write (the report and the entity ids are the same, nothing is stored); ``off`` only
parses.

Source resolution follows the sibling convention, with one deliberate difference: the
script is located by ``asset_id`` (config, else the upstream payload, else the run's
single subject), never by the run's subject alone, because in the alignment pipeline
the subject is the CUT and the script is a different asset.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections import Counter
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.service_urls import ServicePaths, service_url  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from omc_payload import SCOPE, plan_requests  # noqa: E402
from screenplay_formats import (  # noqa: E402
    FORMATS,
    Screenplay,
    UnsupportedScreenplayError,
    detect_format,
    parse_screenplay,
)

__all__ = ["handler", "MissingScriptError", "scene_records"]

logger = logging.getLogger(__name__)

#: A screenplay is text; a feature-length FDX is well under a megabyte. Anything past
#: this is not a script, and reading it into a Lambda to find out is the costly way.
DEFAULT_MAX_SOURCE_BYTES = 10 * 1024 * 1024

#: How many times one import request is re-posted when the route runs out of time
#: (``complete: false``). Every re-post converges on what the last one wrote.
MAX_REPOSTS = 4

SOURCE_ACCEPTS = ("source/original",)
IMPORT_MODES = ("write", "dry_run", "off")


class MissingScriptError(ValueError):
    """No script asset or source could be resolved."""


class PackageNotInstalledError(ValueError):
    """The tenant does not publish the types a screenplay lands on."""


def _configured(value: Any) -> str | None:
    """A config string that was actually set — not blank, not an unresolved template."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and "{{" not in text else None


def _script_asset_id(config: dict[str, Any], data: dict[str, Any], ctx: NodeContext) -> str:
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    candidates = (
        config.get("asset_id"),
        detail.get("asset_id"),
        data.get("asset_id"),
        data.get("assetId"),
    )
    for candidate in candidates:
        resolved = _configured(candidate)
        if resolved:
            return resolved
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    if len(subjects) == 1:
        return str(subjects[0])
    raise MissingScriptError("No script asset: set asset_id, or run on a single script asset.")


def _source_uri(config: dict[str, Any], asset_id: str, ctx: NodeContext) -> str:
    configured = _configured(config.get("source_uri"))
    if configured:
        if not configured.startswith("s3://"):
            raise ValueError(f"source_uri must be an s3:// URI: {configured}")
        return configured
    # The middleware pre-resolved the run's subject; it is the script only when the run
    # is ON the script. In the alignment pipeline the subject is the cut, and the script
    # is resolved by its own id.
    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        uri = subject.primary().uri
        if uri:
            return uri
    resolved = ctx.assets.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
    uri = resolved.primary().uri
    if not uri:
        raise MissingScriptError(f"Script asset {asset_id!r} has no readable source/original.")
    return uri


def _read(ctx: NodeContext, uri: str, max_bytes: int) -> bytes:
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI: {uri!r}")
    head = ctx.s3.client.head_object(Bucket=bucket, Key=key)
    size = int(head.get("ContentLength") or 0)
    if size > max_bytes:
        raise ValueError(f"Source is {size} bytes; the ceiling for a script is {max_bytes}.")
    return ctx.s3.client.get_object(Bucket=bucket, Key=key)["Body"].read()


def _declared_format(config: dict[str, Any], uri: str) -> str | None:
    configured = (_configured(config.get("format")) or "").lower()
    if configured in FORMATS:
        return configured
    extension = uri.rsplit(".", 1)[-1].lower() if "." in uri.rsplit("/", 1)[-1] else ""
    return {"fountain": "fountain", "spmd": "fountain", "fdx": "fdx"}.get(extension)


def _import(
    ctx: NodeContext, batches: list[list[dict[str, Any]]], *, dry_run: bool
) -> tuple[dict[str, Any], dict[str, str]]:
    """Post every batch; return the import summary and each identifier's entity id."""
    url = service_url(ServicePaths.ENTITIES, "import/omc")
    params = {"dryRun": "true"} if dry_run else None
    entities: Counter[str] = Counter()
    links: Counter[str] = Counter()
    problems: list[dict[str, Any]] = []
    entity_ids: dict[str, str] = {}
    for number, batch in enumerate(batches, start=1):
        report: dict[str, Any] = {}
        for _attempt in range(MAX_REPOSTS):
            response = ctx.http.post(url, json=batch, params=params)
            if not 200 <= response.status_code < 300:
                raise RuntimeError(
                    f"OMC import refused batch {number}/{len(batches)} with status "
                    f"{response.status_code}: {_error_message(response)}"
                )
            report = (response.json() or {}).get("data") or {}
            if report.get("complete", True):
                break
        else:
            raise RuntimeError(
                f"OMC import of batch {number}/{len(batches)} did not complete after "
                f"{MAX_REPOSTS} attempts"
            )
        for row in report.get("entities") or []:
            entities[str(row.get("outcome"))] += 1
            identifier = row.get("identifier") or {}
            if identifier.get("scope") == SCOPE and row.get("entityId"):
                entity_ids[str(identifier.get("value"))] = str(row["entityId"])
            if row.get("omcClass") == "NarrativeScene" and "does not publish" in str(
                row.get("reason") or ""
            ):
                raise PackageNotInstalledError(
                    f"{row['reason']} — install the OMC Narrative Package template so a "
                    "screenplay's scenes have a type to land on."
                )
        for row in report.get("links") or []:
            links[str(row.get("outcome"))] += 1
        problems.extend(report.get("problems") or [])
    summary = {
        "mode": "dry_run" if dry_run else "write",
        "batches": len(batches),
        "entities": dict(entities),
        "links": dict(links),
        # Bounded: the full report is the import route's to give; the node keeps a sample.
        "problems": problems[:20],
    }
    return summary, entity_ids


def _error_message(response: Any) -> str:
    try:
        error = (response.json() or {}).get("error") or {}
    except ValueError:
        return ""
    return str(error.get("message") or "")


def scene_records(
    screenplay: Screenplay, identities: dict[int, Any], entity_ids: dict[str, str]
) -> list[dict[str, Any]]:
    """Every scene as the staged artifact carries it — dialogue included."""
    records: list[dict[str, Any]] = []
    for scene in screenplay.scenes:
        identity = identities[scene.ordinal]
        records.append(
            {
                "key": identity.scene,
                "ordinal": scene.ordinal,
                "number": scene.number,
                "heading": scene.heading,
                "int_ext": scene.int_ext,
                "time_of_day": scene.time_of_day,
                "setting": scene.setting,
                "location": scene.location,
                "sub_location": scene.sub_location,
                "page": scene.page,
                "entity_id": entity_ids.get(identity.scene),
                "characters": scene.characters,
                "dialogue": [
                    {"character": line.character, "text": line.text} for line in scene.dialogue
                ],
            }
        )
    return records


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    mode = (_configured(config.get("import_mode")) or "write").lower()
    if mode not in IMPORT_MODES:
        raise ValueError(f"import_mode must be one of {IMPORT_MODES}, not {mode!r}")
    asset_id = _script_asset_id(config, data, ctx)
    source_uri = _source_uri(config, asset_id, ctx)
    max_bytes = int(config.get("max_source_bytes") or DEFAULT_MAX_SOURCE_BYTES)
    raw = _read(ctx, source_uri, max_bytes)

    fmt = detect_format(raw, _declared_format(config, source_uri))
    try:
        screenplay = parse_screenplay(raw, fmt)
    except UnsupportedScreenplayError as exc:
        raise ValueError(str(exc)) from exc
    if not screenplay.scenes:
        raise ValueError(
            f"No scene headings found in the {fmt} script — a scene starts with INT., EXT., "
            "EST., INT./EXT. or I/E (or a forced '.' heading in Fountain)."
        )

    production = _configured(config.get("production_entity_id"))
    plan = plan_requests(screenplay, anchor=production or asset_id, production_entity_id=production)
    import_summary: dict[str, Any] = {
        "mode": "off",
        "batches": len(plan.batches),
        "entities": {},
        "links": {},
        "problems": [],
    }
    entity_ids: dict[str, str] = {}
    if mode != "off":
        import_summary, entity_ids = _import(ctx, plan.batches, dry_run=mode == "dry_run")

    records = scene_records(screenplay, plan.identities, entity_ids)
    dialogue_lines = sum(len(r["dialogue"]) for r in records)
    characters = sorted({c for r in records for c in r["characters"]})
    locations = sorted({r["location"] for r in records if r["location"]})
    artifact_uri = ctx.save_artifact(
        "screenplay.json",
        json.dumps(
            {"format": fmt, "title": screenplay.title, "asset_id": asset_id, "scenes": records},
            ensure_ascii=False,
        ).encode("utf-8"),
        "application/json",
    )

    log.info(
        "SCREENPLAY_PARSE_COMPLETED",
        extra={
            "journal_event": "SCREENPLAY_PARSE_COMPLETED",
            "asset_id": asset_id,
            "format": fmt,
            "scene_count": len(records),
            "character_count": len(characters),
            "import_mode": import_summary["mode"],
            "import_entities": import_summary["entities"],
            "import_links": import_summary["links"],
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "format": fmt,
            "title": screenplay.title,
            # The staged screenplay — dialogue and all — for script-align. A feature is
            # thousands of lines, which does not belong in Step Functions state.
            "screenplay": {
                "uri": artifact_uri,
                "scene_count": len(records),
                "dialogue_line_count": dialogue_lines,
            },
            # The scenes WITHOUT their dialogue: small enough to carry, and what a branch
            # or a notification wants.
            "scenes": [
                {
                    "key": r["key"],
                    "number": r["number"],
                    "heading": r["heading"],
                    "int_ext": r["int_ext"],
                    "time_of_day": r["time_of_day"],
                    "location": r["location"],
                    "entity_id": r["entity_id"],
                    "line_count": len(r["dialogue"]),
                }
                for r in records
            ],
            "import": import_summary,
            "summary": {
                "format": fmt,
                "scene_count": len(records),
                "numbered_scene_count": sum(1 for r in records if r["number"]),
                "character_count": len(characters),
                "location_count": len(locations),
                "dialogue_line_count": dialogue_lines,
            },
        }
    )

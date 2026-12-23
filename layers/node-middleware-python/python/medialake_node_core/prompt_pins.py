"""Pin a pipeline execution's prompt bindings to exact versions.

A node binds a prompt by a major range (``^2``), a label or an exact version. Ranges
and labels move: a publish between two steps of one execution, or between two Map
iterations, would otherwise run two versions of the same prompt in one run and
record an attribution that names a version some steps never used. So an execution
resolves each binding ONCE and pins the version for every step, Map iteration,
collect re-submit, retry and replay.

The pin set is one document under the execution prefix, ``prompt-pins.json``:
``{"<promptId>|<reference>": {"promptId", "version", "contentDigest", "pinnedAt",
"pinnedBy"}}``. The first node that needs a binding resolves it through the Prompt
Service (``GET /prompts/{ref}/resolve``) and writes the document with an S3
conditional put (``If-None-Match: *``); a concurrent iteration that loses the race
re-reads the winner's document. Later steps read the pins and substitute the exact
``version`` into their ``prompt`` reference before the Models call compiles it.

Nothing here is a cache: a pin is the run's decision, kept with the run's other
artefacts, and it is never read across executions.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from datetime import UTC, datetime
from typing import Any

from .service_urls import ServicePaths, service_url

logger = logging.getLogger(__name__)

PINS_OBJECT = "prompt-pins.json"

#: Config keys that carry a prompt reference (``prompt_reference`` is agent-task's).
REFERENCE_KEYS: tuple[str, ...] = ("prompt", "prompt_reference")


class PromptPinError(RuntimeError):
    """A binding could not be resolved to a version, so the run cannot start the step."""


def binding_key(ref: dict[str, Any]) -> str:
    """One pin per ``(promptId, binding)``; a pipeline may bind two majors of a prompt."""
    binding = ref.get("version") or ref.get("label") or ref.get("range") or "latest"
    return f"{ref.get('promptId')}|{binding}"


def needs_pin(value: Any) -> bool:
    """A Prompt Service reference without an exact version and not an inline prompt."""
    return (
        isinstance(value, dict)
        and bool(value.get("promptId"))
        and not value.get("version")
        and not isinstance(value.get("inline"), dict)
    )


def references_in(config: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``(config key, reference)`` for every prompt reference that needs a pin."""
    return [(k, config[k]) for k in REFERENCE_KEYS if needs_pin(config.get(k))]


def pins_uri(execution_prefix: str, data_bucket: str) -> str:
    return f"s3://{data_bucket}/{execution_prefix.rstrip('/')}/{PINS_OBJECT}"


def _is_not_found(exc: BaseException) -> bool:
    code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", "")) if hasattr(exc, "response") else ""
    return code in ("NoSuchKey", "404", "NotFound") or exc.__class__.__name__ in ("NoSuchKey", "KeyError")


def read_pins(s3: Any, uri: str) -> dict[str, Any]:
    """The execution's pin document, or ``{}`` when no step has pinned anything yet."""
    try:
        data = s3.get_json(uri)
    except Exception as exc:
        if _is_not_found(exc):
            return {}
        raise
    return data if isinstance(data, dict) else {}


def resolve_reference(http: Any, ref: dict[str, Any], *, tenant_id: str) -> dict[str, Any]:
    """Ask the Prompt Service for the exact version a reference names."""
    query = {k: ref[k] for k in ("version", "label", "range") if ref.get(k)}
    url = service_url(ServicePaths.PROMPTS, f"{urllib.parse.quote(str(ref['promptId']), safe='')}/resolve")
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    response = http.get(url, headers={"X-Tenant-ID": tenant_id}, timeout=15)
    body = response.json() if hasattr(response, "json") else response
    data = body.get("data", body) if isinstance(body, dict) else {}
    version = str(data.get("version") or "")
    if not version:
        raise PromptPinError(f"the Prompt Service named no version for {binding_key(ref)}")
    return {
        "promptId": str(data.get("promptId") or ref["promptId"]),
        "version": version,
        "contentDigest": str(data.get("contentDigest") or ""),
    }


def _write_pins_once(s3: Any, uri: str, pins: dict[str, Any]) -> bool:
    """Create the document if absent. True when this writer won."""
    from .s3_helpers import parse_s3_uri

    bucket, key = parse_s3_uri(uri)
    body = json.dumps(pins, sort_keys=True).encode("utf-8")
    try:
        s3.client.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            IfNoneMatch="*",
        )
        return True
    except Exception as exc:
        code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", "")) if hasattr(exc, "response") else ""
        if code in ("PreconditionFailed", "412", "ConditionalRequestConflict"):
            return False
        raise


def pin_prompt_references(
    config: dict[str, Any],
    *,
    s3: Any,
    http: Any,
    tenant_id: str,
    execution_prefix: str,
    data_bucket: str,
    node_run_id: str = "",
    log: Any = None,
) -> dict[str, Any]:
    """Return ``config`` with every prompt reference pinned to the execution's version.

    Reads the pin document; resolves and records any binding not yet pinned (first
    use wins, concurrent writers converge on the first document); substitutes the
    exact ``version`` for the ``range``/``label``. A config with no reference to pin
    is returned unchanged, with no I/O.
    """
    refs = references_in(config)
    if not refs:
        return config
    log = log or logger
    uri = pins_uri(execution_prefix, data_bucket)
    pins = read_pins(s3, uri)
    missing = [(k, r) for k, r in refs if binding_key(r) not in pins]
    if missing:
        now = datetime.now(UTC).isoformat()
        fresh = dict(pins)
        for _key, ref in missing:
            resolved = resolve_reference(http, ref, tenant_id=tenant_id)
            fresh[binding_key(ref)] = {**resolved, "pinnedAt": now, "pinnedBy": node_run_id}
        if pins:
            # The document exists but lacks this binding (a later node binds another
            # prompt): extend it. Two writers extending at once both write a superset
            # of the same first pins; a lost update only re-resolves a binding that no
            # earlier step has used yet, so no step ever sees two versions.
            s3.put_json(uri, fresh)
            pins = fresh
        elif _write_pins_once(s3, uri, fresh):
            pins = fresh
        else:
            pins = read_pins(s3, uri)
            for _key, ref in missing:
                if binding_key(ref) not in pins:
                    pins[binding_key(ref)] = fresh[binding_key(ref)]
        log.info(
            "prompt bindings pinned for this execution",
            extra={"pins": {k: v["version"] for k, v in pins.items()}},
        )

    out = dict(config)
    for key, ref in refs:
        pin = pins[binding_key(ref)]
        pinned = {k: v for k, v in ref.items() if k not in ("range", "label")}
        pinned["version"] = pin["version"]
        # Keep what the author bound, for logs and attribution.
        pinned["pinnedFrom"] = ref.get("label") or ref.get("range") or "latest"
        out[key] = pinned
    return out

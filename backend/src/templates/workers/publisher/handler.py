"""Publisher worker — Lambda entry over the shared publish pipeline.

Thin wrapper that builds a :class:`infra.publisher.Publisher` from the
environment and dispatches a publish invocation. The IAM publish API and the
``TemplateCatalogSeeder`` call ``infra.publisher`` directly (synchronously); this
handler supports direct/async invocation.

Invocation event::

    {"action": "publish_resource", "manifest": {...}, "bodyB64": "<base64>",
     "release": {"released_at": "2026-09-19", "change_kind": "fix", "notes": "..."}}
    {"action": "publish_package", "manifest": {...}, "version": "1.2.0",
     "availableResources": {"<resource_id>": ["1.2.4", ...]},
     "release": {...}}

``release`` is the release record in the shape of ``release.yaml``; a
publish without one is a deploy instant, which is the thing the versioning
contract removed. ``api_version`` may be omitted.

"""

from __future__ import annotations

import base64
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.manifests import parse_source_manifest
from infra.publisher import build_publisher

from shared_utilities import background_middleware
from shared_utilities.release import ReleaseRecord, parse_release_record

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Publish a source manifest (direct/async invocation)."""
    publisher = build_publisher()
    action = event.get("action")
    manifest = parse_source_manifest(event["manifest"])
    release = _release_from_event(event)

    if action == "publish_resource":
        body = base64.b64decode(event.get("bodyB64", "") or "")
        record = publisher.publish_standalone_resource(manifest, body, release=release)
        return {
            "standaloneResourceId": record.standalone_resource_id,
            "resourceVersion": record.resource_version,
        }

    if action == "publish_package":
        available = {k: set(v) for k, v in (event.get("availableResources") or {}).items()}
        published = publisher.publish_package(
            manifest, version=event["version"], available_resources=available, release=release
        )
        return {
            "packageId": published.package_id,
            "packageReleaseVersion": published.package_release_version,
        }

    raise ValueError(f"unknown publish action: {action!r}")


def _release_from_event(event: dict[str, Any]) -> ReleaseRecord:
    raw = event.get("release")
    if not isinstance(raw, dict):
        raise ValueError("publish event needs a 'release' record (released_at, change_kind, notes)")
    return parse_release_record(
        {"api_version": "medialake.release/v1", **raw}, path="event.release"
    )

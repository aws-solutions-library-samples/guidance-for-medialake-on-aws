"""The one throwaway connector type, ``fake-landing``, for every test of the landing shape.

No shipped type is used: the platform must work from a declaration alone, so the tests give
it one that names no real provider's settings. The provisioning tests (plan, bucket,
endpoint), the route tests (setup, sync, wire) and the end-to-end test all read this one
definition; a test that needs a variant asks for it with :func:`template`.

The type has a landing bucket (its ingest package is the published S3 one), a source
storage, a ``notify`` endpoint with a profile context, and a customer-side ``setup`` whose
``clientId`` and ``audience`` are typed back after the customer deploys.
"""

from __future__ import annotations

import copy
from typing import Any

from connectors.domain.declaration import ConnectorDeclaration, declaration_of

FAKE_TYPE = "fake-landing"
VERSION = "1.0.0"
DEPLOYED_VERSION = f"{FAKE_TYPE}#{VERSION}"

_TEXT = {"type": "text", "label": "x"}

#: ``clientId`` and ``audience`` are what the customer types back after the deploy
#: (``setup.outputs``), so they are required settings that create must not require.
TEMPLATE: dict[str, Any] = {
    "name": FAKE_TYPE,
    "parameters": [
        {"name": "sourceBucket", "required": True, **_TEXT},
        {"name": "projectId", "required": True, **_TEXT},
        {"name": "clientId", "required": True, **_TEXT},
        {"name": "audience", "required": True, **_TEXT},
        {"name": "note", **_TEXT},
    ],
    "capabilities": ["poll", "notify", "sync", "setup"],
    "landing_bucket": {"ingest": {"connector": "s3", "version": "1.1.0"}},
    "source_storage": {"provider": "gcs", "bucket": "sourceBucket", "account": "projectId"},
    "setup": {
        "kind": "git",
        "path": "customer/",
        "values": [
            {"name": "aws_account_id", "from": "aws_account_id"},
            {"name": "bucket_name", "from": "setting:sourceBucket"},
            {"name": "endpoint", "from": "endpoint_url"},
        ],
        "pack": "medialake_setup",
        "secrets": [{"name": "eventKey", "from": "webhook_key"}],
        "outputs": ["clientId", "audience"],
    },
    "webhook": {
        "profile": "fake_profile",
        "context": {
            "audience": "{endpoint_url}",
            "sender": "push-{connector_short_id}@{setting:projectId}.example",
        },
    },
    "lambda": {"memory_mb": 512, "timeout_seconds": 60},
    "environment": {"required": ["CONNECTOR_ID", "LANDING_BUCKET"]},
}


def template(**changes: Any) -> dict[str, Any]:
    """A copy of :data:`TEMPLATE` with ``changes`` applied to its top level; a value of
    ``None`` removes that block."""
    out = copy.deepcopy(TEMPLATE)
    for key, value in changes.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def template_without_setup() -> dict[str, Any]:
    """The same type with no ``setup``: a type that needs nothing from the customer."""
    out = template(setup=None)
    out["capabilities"] = ["poll", "notify", "sync"]
    # Nothing is typed back after a deploy, so its two settings do not exist.
    out["parameters"] = [p for p in out["parameters"] if p["name"] not in ("clientId", "audience")]
    return out


def declaration(**changes: Any) -> ConnectorDeclaration:
    """The ``fake-landing`` declaration, with ``changes`` applied to the template's top level."""
    return declaration_of(template(**changes), strict=True)


def declaration_without_blocks() -> ConnectorDeclaration:
    """A type with no landing bucket, no source storage and no setup, and no setting that
    names an S3 bucket: it has no S3 storage at all."""
    out = template(setup=None, landing_bucket=None, source_storage=None, webhook=None)
    out["capabilities"] = ["poll", "notify", "sync"]
    return declaration_of(out, strict=True)


def without_setup() -> ConnectorDeclaration:
    """The same type with no setup: a type that needs nothing from the customer."""
    return declaration_of(template_without_setup(), strict=True)

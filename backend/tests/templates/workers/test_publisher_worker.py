"""Publisher worker — the direct/async publish entry carries a release record (R2).

The worker used to call the publisher without one, which after the versioning
contract made ``release`` required was a TypeError on every invocation.
"""

from __future__ import annotations

import base64
from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.release import ReleaseRecordError

_MANIFEST = {
    "api_version": "medialake.templates/v1",
    "kind": "StandaloneResource",
    "metadata": {
        "standalone_resource_id": "review-system-prompt",
        "name": "Review System Prompt",
        "kind": "prompt",
    },
    "spec": {
        "declared_version": "3.1.2",
        "body": {"content_type": "application/yaml", "path": "body.yaml"},
    },
}
_RELEASE = {"released_at": "2026-09-19", "change_kind": "fix", "notes": "Tighter wording."}


def _context() -> MagicMock:
    """The Powertools middleware reads the Lambda context, so it cannot be ``None``."""
    ctx = MagicMock()
    ctx.function_name = "ml2-dev-templates-publisher"
    ctx.memory_limit_in_mb = 1024
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:templates-publisher"
    ctx.aws_request_id = "req-1"
    return ctx


def _run(event):
    from workers.publisher import handler as h

    fake = MagicMock()
    fake.publish_standalone_resource.return_value = MagicMock(
        standalone_resource_id="review-system-prompt", resource_version="3.1.2"
    )
    fake.publish_package.return_value = MagicMock(
        package_id="suite", package_release_version="1.0.0"
    )
    with patch.object(h, "build_publisher", return_value=fake):
        result = h.handler(event, _context())
    return fake, result


def test_publish_resource_passes_the_release_record_through():
    fake, result = _run(
        {
            "action": "publish_resource",
            "manifest": _MANIFEST,
            "bodyB64": base64.b64encode(b"system: hi").decode(),
            "release": _RELEASE,
        }
    )
    assert result == {"standaloneResourceId": "review-system-prompt", "resourceVersion": "3.1.2"}
    kwargs = fake.publish_standalone_resource.call_args.kwargs
    assert kwargs["release"].released_at_instant() == "2026-09-19T00:00:00Z"
    assert kwargs["release"].change_kind.value == "fix"


def test_publish_without_a_release_record_is_refused():
    with pytest.raises(ValueError, match="release"):
        _run({"action": "publish_resource", "manifest": _MANIFEST, "bodyB64": ""})


def test_malformed_release_record_is_named():
    with pytest.raises(ReleaseRecordError, match="event.release"):
        _run(
            {
                "action": "publish_resource",
                "manifest": _MANIFEST,
                "bodyB64": "",
                "release": {"released_at": "yesterday", "change_kind": "fix", "notes": "x"},
            }
        )

"""A version move never changes a connector's shape.

A landing connector (one built with a landing bucket and an ingest function) can only run
a version that declares a landing bucket, and a connector built without one can only run a
version that declares none: an upgrade or rollback swaps code, it builds no bucket, ingest
function or role. Both directions are refused by ``settings_for_version`` before anything
is deployed. The shape comes from the record and the target's declaration, never from a
type name, so the tests use the throwaway ``fake-landing`` type.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests._support import fake_landing

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
for _p in (str(SRC / "api"), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_handler_stub = MagicMock()
_handler_stub._parse_lambda_layers = lambda: []
sys.modules.setdefault("handler", _handler_stub)

import provisioning_flow as flow  # noqa: E402

SETTINGS = {"sourceBucket": "a-bucket", "projectId": "a-project"}


def _plain_template() -> dict:
    """The same type with no landing bucket: the shape a connector had before it."""
    out = fake_landing.template(setup=None, landing_bucket=None, source_storage=None, webhook=None)
    out["capabilities"] = ["poll", "sync"]
    out["parameters"] = [p for p in out["parameters"] if p["name"] not in ("clientId", "audience")]
    return out


def _entry(template: dict, version: str) -> SimpleNamespace:
    return SimpleNamespace(
        connector_type=fake_landing.FAKE_TYPE, version=version, template=template
    )


def _plain_record() -> dict:
    return {"connector_id": "c-plain", "status": "active", "config": dict(SETTINGS)}


def _landing_record() -> dict:
    return {
        **_plain_record(),
        "connector_id": "c-landing",
        "landing_bucket_name": "ml-dev-connector-c-landin-x1234567",
        "ingest_function_name": "ml-dev-connector-c-landin-ingest",
    }


@pytest.fixture
def published():
    """The ingest package every landing template pins is published."""
    with patch.object(flow, "repository") as repo:
        repo.get_version_from_catalog.return_value = MagicMock()
        yield repo


def test_a_connector_built_without_a_landing_bucket_cannot_move_to_a_version_that_needs_one(
    published,
):
    target = _entry(fake_landing.template_without_setup(), "2.0.0")

    with pytest.raises(flow.SettingsRefused) as refused:
        flow.settings_for_version(_plain_record(), target)

    assert (refused.value.status, refused.value.code) == (409, "TARGET_NEEDS_LANDING_BUCKET")
    assert "fake-landing#2.0.0" in str(refused.value)
    # Refused on the shape alone: the ingest package was never looked up.
    published.get_version_from_catalog.assert_not_called()


def test_a_landing_connector_cannot_move_to_a_version_without_a_landing_bucket(published):
    target = _entry(_plain_template(), "0.9.0")

    with pytest.raises(flow.SettingsRefused) as refused:
        flow.settings_for_version(_landing_record(), target)

    assert (refused.value.status, refused.value.code) == (409, "TARGET_HAS_NO_LANDING_BUCKET")


def test_a_landing_connector_moves_to_a_landing_version(published):
    target = _entry(fake_landing.template_without_setup(), "1.1.0")

    assert flow.settings_for_version(_landing_record(), target) == SETTINGS


def test_a_connector_without_a_landing_bucket_moves_to_a_version_without_one(published):
    target = _entry(_plain_template(), "1.1.0")

    assert flow.settings_for_version(_plain_record(), target) == SETTINGS
    published.get_version_from_catalog.assert_not_called()

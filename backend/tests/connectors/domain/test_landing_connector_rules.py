"""Small rules of the landing shape that the routes and the sweeper rely on."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from connectors.domain import webhook_lifecycle as hooks
from connectors.domain.declaration import ConfigInvalid
from tests._support import fake_landing

NOW = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)
LANDING = {
    "connector_id": "c1",
    "landing_bucket_name": "ml-dev-connector-c1-x1234567",
    "ingest_function_name": "ml-dev-connector-c1-ingest",
}


class TestIsLandingConnector:
    def test_a_record_with_a_landing_bucket_and_an_ingest_function_is_one(self):
        assert hooks.is_landing_connector(LANDING) is True

    @pytest.mark.parametrize(
        "record",
        [
            None,
            {},
            {"connector_id": "c1", "config": {"bucketName": "customer-bucket"}},
            {"landing_bucket_name": "b"},  # a bucket and no ingest function: not built
            {"ingest_function_name": "f"},
        ],
    )
    def test_any_other_record_is_not(self, record):
        assert hooks.is_landing_connector(record) is False

    def test_delete_takes_the_plain_path_even_with_a_committed_webhook_block(self):
        committed = {**LANDING, "webhook": {"state": "active", "attempt_id": "a"}}
        assert hooks.delete_path(committed, NOW) == "plain"

    def test_another_connector_with_the_same_block_still_takes_the_webhook_path(self):
        other = {"connector_id": "c2", "webhook": {"state": "active", "attempt_id": "a"}}
        assert hooks.delete_path(other, NOW) == "webhook"


class TestOptionalOutputs:
    def test_the_settings_a_customer_types_back_are_not_required(self):
        declaration = fake_landing.declaration()
        config = {"sourceBucket": "b", "projectId": "p"}
        with pytest.raises(ConfigInvalid):
            declaration.validate_config(config)
        assert declaration.with_optional_outputs().validate_config(config) == config

    def test_every_other_required_setting_still_is(self):
        declaration = fake_landing.declaration().with_optional_outputs()
        with pytest.raises(ConfigInvalid):
            declaration.validate_config({"projectId": "p"})  # no sourceBucket

    def test_a_type_without_setup_is_unchanged(self):
        declaration = fake_landing.without_setup()
        assert declaration.with_optional_outputs() is declaration


def test_one_function_deletes_a_bucket_in_the_connectors_domain_and_the_shared_layer():
    """No code path of the connectors service or the shared utilities deletes a bucket but the
    rollback of an empty bucket a failed create just made (``_delete_empty_bucket``): the
    landing bucket of a deleted connector is kept, and no sweep may delete it."""
    root = Path(__file__).resolve().parents[4]
    sites = []
    for base in (root / "backend/src/connectors", root / "layers/shared-utilities/python"):
        for path in base.rglob("*.py"):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"\.delete_bucket\(", line):
                    sites.append((path.relative_to(root).as_posix(), number))
    assert [path for path, _line in sites] == ["backend/src/connectors/api/provisioner.py"]

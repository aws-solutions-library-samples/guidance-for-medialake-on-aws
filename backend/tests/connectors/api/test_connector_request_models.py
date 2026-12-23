"""The connector request contract carries no connector type's fields.

A type's settings travel as one ``config`` object, validated against the type's
declaration by the route — so the request models accept any type the catalog may hold
and any settings object, and refuse only what is malformed for every type.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from connectors.api.models import CreateConnectorRequest, UpdateConnectorRequest


class TestCreateConnectorRequest:
    def test_a_type_and_its_settings(self):
        req = CreateConnectorRequest.model_validate(
            {"name": "News", "connectorType": "tams", "config": {"sourceId": "s"}}
        )
        assert (req.connectorType, req.config) == ("tams", {"sourceId": "s"})

    def test_settings_default_to_none_given(self):
        assert (
            CreateConnectorRequest.model_validate({"name": "n", "connectorType": "s3"}).config == {}
        )

    @pytest.mark.parametrize("connector_type", ["", "S3", "s3 bucket", "../s3", "x" * 64])
    def test_a_type_must_be_a_catalog_name(self, connector_type):
        with pytest.raises(ValidationError):
            CreateConnectorRequest.model_validate({"name": "n", "connectorType": connector_type})

    def test_the_version_policy_is_not_judged_by_the_type_name(self):
        """Whether a type may set versionRetention follows its declaration, which the
        create route holds (``declaration.version_policy_refusal``), not this model."""
        req = CreateConnectorRequest.model_validate(
            {
                "name": "n",
                "connectorType": "example-type",
                "versionRetention": {"mode": "fixed", "maxVersions": 3},
                "importHistory": False,
            }
        )
        assert req.versionRetention.maxVersions == 3 and req.importHistory is False

    def test_the_type_is_required(self):
        with pytest.raises(ValidationError):
            CreateConnectorRequest.model_validate({"name": "n"})

    def test_no_per_type_fields_remain(self):
        assert not {"bucketName", "tamsConfig", "prefixFilter", "bucketOwnership"} & set(
            CreateConnectorRequest.model_fields
        )


class TestUpdateConnectorRequest:
    def test_every_field_is_optional(self):
        req = UpdateConnectorRequest.model_validate({})
        assert (req.name, req.description, req.status, req.config) == (None, None, None, None)

    def test_a_settings_patch_keeps_its_nulls(self):
        """``null`` in a merge patch clears a setting, so it must reach the route."""
        req = UpdateConnectorRequest.model_validate(
            {"config": {"maxConcurrency": None, "prefixFilter": {"include": ["a/"]}}}
        )
        assert req.config == {"maxConcurrency": None, "prefixFilter": {"include": ["a/"]}}

    def test_status_is_active_or_inactive(self):
        with pytest.raises(ValidationError):
            UpdateConnectorRequest.model_validate({"status": "deleted"})

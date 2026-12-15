"""Tests for connector-targeted upload destination resolution.

The prefix jail is a tenant-isolation-relevant boundary: a caller-chosen folder
must never escape the connector's prefix, and a cross-tenant connector id must
read as NOT_FOUND. Connectors are read through the connectors API (faked here at
``_connectors_get``), never from the connectors domain's table.
"""

from __future__ import annotations

import os

import pytest

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

# Import via the FLAT module paths (the Lambda-bundle layout the uploads conftest
# puts on sys.path): connector_targets raises utils.validation.ValidationError, so
# the test must catch the SAME module object, not uploads.utils.validation's copy.
import connector_targets  # noqa: E402
from connector_targets import (  # noqa: E402
    get_connector_for_upload,
    list_upload_connectors,
    managed_intake_destination,
    validate_destination_prefix,
)
from utils.validation import ValidationError  # noqa: E402


class TestDestinationPrefixJail:
    def test_empty_choice_defaults_to_jail_root(self):
        assert validate_destination_prefix(None, "media/incoming") == "media/incoming/"
        assert validate_destination_prefix("", "media/incoming/") == "media/incoming/"

    def test_choice_inside_jail_is_normalized(self):
        assert (
            validate_destination_prefix("media/incoming/2026/august", "media/incoming/")
            == "media/incoming/2026/august/"
        )

    def test_choice_outside_jail_rejected(self):
        with pytest.raises(ValidationError) as exc:
            validate_destination_prefix("other/place/", "media/incoming/")
        assert exc.value.code == "DESTINATION_OUTSIDE_PREFIX"

    def test_traversal_rejected(self):
        for evil in ("media/incoming/../../secrets", "media/incoming/./x", ".."):
            with pytest.raises(ValidationError):
                validate_destination_prefix(evil, "media/incoming/")

    def test_no_jail_allows_any_normalized_folder(self):
        assert validate_destination_prefix("drops/monday", "") == "drops/monday/"
        assert validate_destination_prefix(None, "") == ""

    def test_leading_slash_and_duplicate_slashes_normalized(self):
        assert (
            validate_destination_prefix("/media//incoming///x", "media/incoming/")
            == "media/incoming/x/"
        )


def _connector(**overrides):
    """A ``GET /connectors/{id}`` record: S3's declared settings are under ``config``."""
    config = {
        "bucketName": "intake",
        "bucketRegion": "eu-west-1",
        "prefix": "media/",
        "uploadPermission": "read_write",
    }
    record = {"connectorId": "c-1", "name": "Intake", "status": "active", "config": config}
    for key, value in overrides.items():
        (config if key in config else record)[key] = value
    return record


@pytest.fixture
def api(monkeypatch):
    """A fake connectors API: ``api.routes[(tenant, path)] = (status, body)``."""

    class _Api:
        routes: dict = {}
        calls: list = []

    def fake_get(path, tenant_id):
        _Api.calls.append((tenant_id, path))
        return _Api.routes.get((tenant_id, path), (404, {}))

    _Api.routes = {}
    _Api.calls = []
    monkeypatch.setattr(connector_targets, "_connectors_get", fake_get)
    return _Api


class TestConnectorLookup:
    def test_writable_in_tenant_connector_resolves(self, api):
        api.routes[("t1", "/c-1")] = (200, {"data": _connector()})
        target = get_connector_for_upload("c-1", "t1")
        assert (target["bucket"], target["prefix"], target["region"]) == (
            "intake",
            "media/",
            "eu-west-1",
        )
        assert api.calls == [("t1", "/c-1")]  # scoped to the caller's tenant

    def test_read_only_connector_rejected(self, api):
        api.routes[("t1", "/c-1")] = (200, {"data": _connector(uploadPermission="read_only")})
        with pytest.raises(ValidationError) as exc:
            get_connector_for_upload("c-1", "t1")
        assert exc.value.code == "CONNECTOR_NOT_WRITABLE"

    def test_another_tenants_or_absent_connector_reads_as_not_found(self, api):
        api.routes[("t2", "/c-1")] = (200, {"data": _connector()})
        with pytest.raises(ValidationError) as exc:
            get_connector_for_upload("c-1", "t1")
        assert exc.value.code == "CONNECTOR_NOT_FOUND"

    def test_a_deleted_connector_reads_as_not_found(self, api):
        api.routes[("t1", "/c-1")] = (200, {"data": _connector(status="deleted")})
        with pytest.raises(ValidationError) as exc:
            get_connector_for_upload("c-1", "t1")
        assert exc.value.code == "CONNECTOR_NOT_FOUND"

    @pytest.mark.parametrize("status", [0, 403, 500])
    def test_an_unreachable_or_refusing_api_fails_closed(self, api, status):
        api.routes[("t1", "/c-1")] = (status, {})
        with pytest.raises(ValidationError) as exc:
            get_connector_for_upload("c-1", "t1")
        assert exc.value.code == "CONNECTOR_UPLOADS_UNCONFIGURED"

    def test_an_id_is_escaped_into_the_path(self, api):
        with pytest.raises(ValidationError):
            get_connector_for_upload("../tenants", "t1")
        assert api.calls == [("t1", "/..%2Ftenants")]


class TestTargetPicker:
    def test_lists_writable_connectors_across_pages(self, api):
        api.routes[("t1", "?limit=100")] = (
            200,
            {
                "data": {
                    "items": [
                        _connector(),
                        _connector(uploadPermission="read_only", connectorId="c-2"),
                    ],
                    "pagination": {"nextCursor": "abc="},
                }
            },
        )
        api.routes[("t1", "?limit=100&nextToken=abc%3D")] = (
            200,
            {"data": {"items": [_connector(connectorId="c-3", name="Two")], "pagination": {}}},
        )
        assert list_upload_connectors("t1") == [
            {"id": "c-1", "name": "Intake"},
            {"id": "c-3", "name": "Two"},
        ]

    def test_an_unreachable_api_is_an_empty_picker(self, api):
        api.routes[("t1", "?limit=100")] = (0, {})
        assert list_upload_connectors("t1") == []


def test_no_connectors_table_is_read():
    from pathlib import Path

    source = Path(connector_targets.__file__).read_text()
    assert "boto3" not in source and "CONNECTORS_TABLE" not in source


class TestManagedIntakeDestination:
    """The uploads bucket holds nothing at its top level: an upload through the managed
    intake connector lands in the caller's own root, or under the tenant's shared root
    when they chose a folder there. Found live: the root key was refused with a 403."""

    @staticmethod
    def _dest(chosen):
        return managed_intake_destination(
            chosen, tenant_id="t-1", user_id="u-1", shared_root="shared", user_root="user"
        )

    @pytest.mark.parametrize("chosen", [None, "", "/"])
    def test_no_choice_lands_in_the_callers_own_root(self, chosen):
        assert self._dest(chosen) == "user/t-1/u-1/"

    def test_a_folder_under_the_own_root_is_kept(self):
        assert self._dest("user/t-1/u-1/holiday") == "user/t-1/u-1/holiday/"

    def test_a_folder_under_the_tenants_shared_root_is_kept(self):
        assert self._dest("/shared/t-1/promo/") == "shared/t-1/promo/"

    @pytest.mark.parametrize(
        "chosen",
        [
            "promo/",
            "scratch/",
            "user/t-1/u-2/",
            "user/t-2/u-1/",
            "shared/t-2/",
            "shared/t-1-other/",
        ],
    )
    def test_anywhere_else_is_refused(self, chosen):
        with pytest.raises(ValidationError) as err:
            self._dest(chosen)
        assert err.value.code == "DESTINATION_OUTSIDE_PREFIX"

    def test_traversal_out_of_the_shared_root_is_refused(self):
        with pytest.raises(ValidationError) as err:
            self._dest("shared/t-1/../../user/t-2/u-9/")
        assert err.value.code == "INVALID_DESTINATION"


class TestConnectorRouteUsesTheManagedRoots:
    @staticmethod
    def _key_for(bucket, prefix=""):
        from types import SimpleNamespace
        from unittest.mock import patch

        from api import handler as mod

        seen = {}
        body = SimpleNamespace(
            file_name="clip.mp4", file_type="video/mp4", file_size=10, destination_prefix=None
        )
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: body,
            get_current_context=lambda: SimpleNamespace(tenant_id="t-1", user_id="u-1"),
            validate_asset_upload=lambda *_a, **_k: None,
            get_connector_for_upload=lambda *_a: {
                "bucket": bucket,
                "prefix": prefix,
                "region": "us-east-1",
            },
            _mint_targeted_upload=lambda _b, **kw: seen.update(kw) or {},
            json_response=lambda payload: payload,
        ):
            mod.create_connector_presigned_url("c-1")
        return seen["s3_key"]

    def test_the_managed_intake_bucket_gets_the_callers_root(self):
        from config import S3_BUCKET

        assert self._key_for(S3_BUCKET) == "user/t-1/u-1/clip.mp4"

    def test_a_customer_bucket_keeps_its_own_layout(self):
        assert self._key_for("customer-live-channel", "incoming/") == "incoming/clip.mp4"

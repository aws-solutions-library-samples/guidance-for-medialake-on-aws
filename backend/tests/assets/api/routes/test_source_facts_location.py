"""``PUT /assets/{id}/source-facts`` with ``location``: the asset's Original location.

The copying connector reports where the file is in the source system. The Assets service
keeps it as the Original (``origin: external``) on the asset's source component, under
the caller's source root, and never changes the copy's own location.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.storage_roots import Locator, StorageRoot

from tests.assets.api.routes import test_manage_source_facts as base
from tests.assets.api.routes.test_manage_source_facts import _ROUTE, BOX, T, _ctx, _put, _stored

# The route suite's fixtures: a moto table holding the asset, the caller, the publishers.
repo = base.repo
ctx = base.ctx
lifecycle_events = base.lifecycle_events
announced = base.announced

REP, COMP = "rep-src", "comp-main"
COPY_URI = "s3://ml-dev-connector-box-conn-xabc1234/raw/clip.mxf"


class FakeRoots:
    """Stands in for the route's ``RootDirectory``: one tenant's roots by id."""

    def __init__(self, roots: dict[str, StorageRoot]):
        self.roots = roots
        self.asked: list[tuple[str, str]] = []

    def get(self, tenant_id, root_id):
        self.asked.append((tenant_id, root_id))
        root = self.roots.get(root_id)
        return root if root is not None and root.tenant_id == tenant_id else None


def _source_root(provider="gcs", bucket="acme-raw", account="", connector=BOX, tenant=T):
    return StorageRoot(
        root_id=f"source:{connector}",
        tenant_id=tenant,
        locator=Locator(provider=provider, bucket=bucket, region="", account_id=account),
        config_rev=1,
    )


@pytest.fixture
def roots():
    fake = FakeRoots({f"source:{BOX}": _source_root()})
    with patch(f"{_ROUTE}._roots", fake):
        yield fake


@pytest.fixture
def copied(repo):
    """The asset's source representation, its component and the S3 copy."""
    repo.put_representation(
        T, "a1", {"representation_id": REP, "asset_id": "a1", "purposes": ["source/original"]}
    )
    repo.put_component(T, "a1", REP, {"component_id": COMP})
    repo.put_location(
        T,
        "a1",
        REP,
        COMP,
        {
            "location_id": "loc-copy",
            "component_id": COMP,
            "root_id": BOX,
            "provider": "s3",
            "key": "raw/clip.mxf",
            "uri": COPY_URI,
            "origin": "connector",
            "storage_status": "available",
        },
    )
    return repo


def _locations(repo, *, include_external=True):
    return repo.list_locations(T, "a1", include_external=include_external)


def _original(repo):
    (found,) = [loc for loc in _locations(repo) if loc.get("origin") == "external"]
    return found


def _copy(repo):
    (found,) = [loc for loc in _locations(repo) if loc.get("origin") != "external"]
    return found


LOCATION = {"key": "raw/clip.mxf", "versionId": "1734561234567890", "state": "available"}


def test_a_location_report_writes_the_original_on_the_source_component(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    status, body = _put({"location": LOCATION}, lambda_context)
    assert status == 200, body
    assert body["data"]["changed"] is True
    original = _original(copied)
    assert original["root_id"] == f"source:{BOX}"
    assert original["representation_id"] == REP and original["component_id"] == COMP
    assert original["provider"] == "gcs" and original["key"] == "raw/clip.mxf"
    assert original["uri"] == "gs://acme-raw/raw/clip.mxf"
    assert original["object_version_id"] == "1734561234567890"
    assert original["storage_status"] == "available"
    # The byte readers' view is unchanged.
    assert [loc["uri"] for loc in _locations(copied, include_external=False)] == [COPY_URI]
    assert copied.find_locptr(T, "gcs", original["uri"]) is None
    # The root asked for is the caller's own, in the caller's tenant.
    assert roots.asked == [(T, f"source:{BOX}")]


def test_an_azure_source_names_the_account_and_container(
    copied, ctx, lifecycle_events, announced, lambda_context
):
    fake = FakeRoots({f"source:{BOX}": _source_root("azure-blob", "media", "acmestore")})
    with patch(f"{_ROUTE}._roots", fake):
        status, _ = _put(
            {"location": {"key": "2026/clip.mov", "state": "available"}}, lambda_context
        )
    assert status == 200
    assert _original(copied)["uri"] == "https://acmestore.blob.core.windows.net/media/2026/clip.mov"


def test_another_provider_uses_its_own_scheme(
    copied, ctx, lifecycle_events, announced, lambda_context
):
    fake = FakeRoots({f"source:{BOX}": _source_root("box", "")})
    with patch(f"{_ROUTE}._roots", fake):
        status, _ = _put({"location": {"key": "files/123", "state": "available"}}, lambda_context)
    assert status == 200
    assert _original(copied)["uri"] == "box://files/123"


def test_removed_at_source_deletes_the_original_and_never_the_copy(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    _put({"location": LOCATION, "sequence": 1}, lambda_context)
    status, _ = _put({"removedAtSource": True, "sequence": 2}, lambda_context)
    assert status == 200
    assert _original(copied)["storage_status"] == "deleted"
    assert _copy(copied)["storage_status"] == "available"
    # A restore at the source makes it available again.
    _put({"removedAtSource": False, "sequence": 3}, lambda_context)
    assert _original(copied)["storage_status"] == "available"


def test_a_deleted_state_deletes_the_original(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    _put({"location": {**LOCATION, "state": "deleted"}}, lambda_context)
    assert _original(copied)["storage_status"] == "deleted"
    assert _copy(copied)["storage_status"] == "available"


def test_a_new_version_moves_the_originals_version(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    _put({"location": LOCATION, "sequence": 1}, lambda_context)
    _put({"location": {**LOCATION, "versionId": "2"}, "sequence": 2}, lambda_context)
    assert _original(copied)["object_version_id"] == "2"
    # Still one Original: the row is updated, not added.
    assert len(_locations(copied)) == 2


def test_a_repeat_changes_nothing(copied, ctx, roots, lifecycle_events, announced, lambda_context):
    _put({"location": LOCATION}, lambda_context)
    before = _original(copied)
    status, body = _put({"location": LOCATION}, lambda_context)
    assert status == 200 and body["data"]["changed"] is False
    assert _original(copied) == before


def test_a_stale_report_leaves_the_original_alone(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    _put({"location": {**LOCATION, "versionId": "9"}, "sequence": 5}, lambda_context)
    status, body = _put({"location": {**LOCATION, "versionId": "8"}, "sequence": 4}, lambda_context)
    assert status == 409 and body["error"]["code"] == "SOURCE_FACTS_STALE"
    assert _original(copied)["object_version_id"] == "9"


def test_another_connectors_worker_cannot_write_an_original(
    copied, roots, lifecycle_events, announced, lambda_context
):
    """Deny: the caller's connector (from the authorizer) is not the recorded source."""
    roots.roots["source:other-conn"] = _source_root(connector="other-conn")
    with patch(f"{_ROUTE}.get_current_context", return_value=_ctx("other-conn")):
        status, _ = _put({"location": LOCATION}, lambda_context)
    assert status == 403
    assert _locations(copied) == [_copy(copied)]
    assert "location" not in _stored(copied)["source_facts"]
    assert roots.asked == []


def test_a_missing_source_root_changes_nothing_and_can_be_retried(
    copied, ctx, lifecycle_events, announced, lambda_context
):
    with patch(f"{_ROUTE}._roots", FakeRoots({})):
        status, body = _put({"location": LOCATION, "name": "x.mxf"}, lambda_context)
    assert status == 409 and body["error"]["code"] == "SOURCE_ROOT_NOT_FOUND"
    assert len(_locations(copied)) == 1
    assert "name" not in _stored(copied)["source_facts"]


def test_another_tenants_source_root_is_not_used(
    copied, ctx, lifecycle_events, announced, lambda_context
):
    fake = FakeRoots({f"source:{BOX}": _source_root(tenant="tenant-2")})
    with patch(f"{_ROUTE}._roots", fake):
        status, body = _put({"location": LOCATION}, lambda_context)
    assert status == 409 and body["error"]["code"] == "SOURCE_ROOT_NOT_FOUND"


def test_an_asset_without_a_source_component_changes_nothing(
    repo, ctx, roots, lifecycle_events, announced, lambda_context
):
    status, body = _put({"location": LOCATION}, lambda_context)
    assert status == 409 and body["error"]["code"] == "SOURCE_COMPONENT_NOT_FOUND"
    assert "location" not in _stored(repo)["source_facts"]


@pytest.mark.parametrize(
    "location",
    [
        {"key": "", "state": "available"},
        {"key": "x" * 1025, "state": "available"},
        {"key": "é" * 513, "state": "available"},
        {"key": "k", "state": "gone"},
        {"state": "available"},
        {"key": "k", "state": "available", "uri": "s3://elsewhere/k"},
    ],
)
def test_a_malformed_location_is_a_validation_error(
    copied, ctx, roots, lifecycle_events, announced, lambda_context, location
):
    assert _put({"location": location}, lambda_context)[0] == 400
    assert len(_locations(copied)) == 1


def test_the_key_is_kept_byte_for_byte(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    status, _ = _put({"location": {"key": " raw/a b ", "state": "available"}}, lambda_context)
    assert status == 200
    assert _original(copied)["key"] == " raw/a b "


def _read(repo, lambda_context, include="externalLocations"):
    import json

    from api.handler import handler

    from tests.assets.api.test_handler import _event

    with (
        patch("api.routes.get_asset._repository", repo),
        patch(
            "api.routes.get_asset.get_current_context",
            return_value=MagicMock(tenant_id=T, user_id="u1", permissions=["assets:*"]),
        ),
    ):
        resp = handler(
            _event(
                "GET",
                "/assets/a1",
                path_params={"asset_id": "a1"},
                query_params={"include": include} if include else None,
            ),
            lambda_context,
        )
    assert resp["statusCode"] == 200, resp["body"]
    return json.loads(resp["body"])["data"]


def test_the_asset_read_returns_the_original_after_the_copy(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    _put({"location": LOCATION}, lambda_context)
    data = _read(copied, lambda_context)
    (rep,) = data["representations"]
    (component,) = rep["components"]
    copy, original = component["locations"]
    assert copy["uri"] == COPY_URI and copy["origin"] == "connector"
    assert original["origin"] == "external"
    assert original["uri"] == "gs://acme-raw/raw/clip.mxf"
    assert original["rootId"] == f"source:{BOX}" and original["key"] == "raw/clip.mxf"
    assert original["objectVersionId"] == "1734561234567890"
    assert original["storageStatus"] == "available"


def test_an_asset_without_an_original_reads_as_before(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    data = _read(copied, lambda_context)
    (component,) = data["representations"][0]["components"]
    assert [loc["uri"] for loc in component["locations"]] == [COPY_URI]


def test_the_largest_key_is_accepted(
    copied, ctx, roots, lifecycle_events, announced, lambda_context
):
    status, _ = _put({"location": {"key": "é" * 512, "state": "available"}}, lambda_context)
    assert status == 200

"""``GET /assets/{id}``: the Original location only with ``?include=externalLocations``.

Nodes and pipelines read the asset response and take a location from it, so the
Original (``origin: external``, a record of where the file lives in the source system)
is shown only to a caller that asks for it. Without the parameter the response is
byte-for-byte the one an asset without an Original gets.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.original_location import original_row
from domain.storage_roots import Locator, StorageRoot

from tests.assets.api.routes import test_manage_source_facts as base
from tests.assets.api.routes.test_manage_source_facts import BOX, T
from tests.assets.api.routes.test_source_facts_location import copied  # noqa: F401
from tests.assets.api.test_handler import _event

repo = base.repo  # the route suite's moto table fixture

REP, COMP = "rep-src", "comp-main"
COPY_URI = "s3://ml-dev-connector-box-conn-xabc1234/raw/clip.mxf"
ORIGINAL_URI = "gs://acme-raw/raw/clip.mxf"


def _add_original(repo):
    root = StorageRoot(
        root_id=f"source:{BOX}",
        tenant_id=T,
        locator=Locator(provider="gcs", bucket="acme-raw", region=""),
        config_rev=1,
    )
    row = original_row(
        root,
        representation_id=REP,
        component_id=COMP,
        location={"key": "raw/clip.mxf", "state": "available"},
        removed_at_source=False,
        now_iso="2026-12-19T00:00:00Z",
    )
    repo.put_source_facts(
        T,
        "a1",
        {"connector_id": BOX, "file_id": "f", "system": "gcs"},
        expected_revision=None,
        original=row,
    )


def _get(repo, lambda_context, *, include=None, tenant=T):
    from api.handler import handler

    with (
        patch("api.routes.get_asset._repository", repo),
        patch(
            "api.routes.get_asset.get_current_context",
            return_value=MagicMock(tenant_id=tenant, user_id="u1", permissions=["assets:*"]),
        ),
    ):
        return handler(
            _event(
                "GET",
                "/assets/a1",
                path_params={"asset_id": "a1"},
                query_params={"include": include} if include is not None else None,
            ),
            lambda_context,
        )


def _uris(resp):
    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    (component,) = data["representations"][0]["components"]
    return component["locations"]


def test_with_the_flag_the_original_follows_the_copy(copied, lambda_context):  # noqa: F811
    _add_original(copied)
    copy, original = _uris(_get(copied, lambda_context, include="externalLocations"))
    assert copy["uri"] == COPY_URI and copy["origin"] == "connector"
    assert original["uri"] == ORIGINAL_URI and original["origin"] == "external"


def test_without_the_flag_the_original_is_absent(copied, lambda_context):  # noqa: F811
    _add_original(copied)
    locations = _uris(_get(copied, lambda_context))
    assert [loc["uri"] for loc in locations] == [COPY_URI]


def test_without_the_flag_the_response_is_byte_for_byte_the_one_without_an_original(
    copied,  # noqa: F811
    lambda_context,
):
    before = _get(copied, lambda_context)
    _add_original(copied)
    after = _get(copied, lambda_context)
    # The facts row the writer adds shows in the read as ``sourceFacts``; compare the tree.
    body_before = json.loads(before["body"])["data"]["representations"]
    body_after = json.loads(after["body"])["data"]["representations"]
    assert json.dumps(body_before, sort_keys=True) == json.dumps(body_after, sort_keys=True)
    assert "gs://" not in after["body"] and "external" not in after["body"]


def test_other_includes_alone_do_not_show_the_original(copied, lambda_context):  # noqa: F811
    _add_original(copied)
    for include in ("representations", "versions,metadata-summary", "relationships"):
        locations = _uris(_get(copied, lambda_context, include=include))
        assert [loc["uri"] for loc in locations] == [COPY_URI], include


def test_the_flag_combines_with_the_other_includes(copied, lambda_context):  # noqa: F811
    _add_original(copied)
    resp = _get(copied, lambda_context, include="versions,externalLocations")
    assert [loc["origin"] for loc in _uris(resp)] == ["connector", "external"]


def test_an_asset_without_an_original_reads_the_same_with_the_flag(
    copied,  # noqa: F811
    lambda_context,
):
    plain = _get(copied, lambda_context)
    flagged = _get(copied, lambda_context, include="externalLocations")
    assert _uris(plain) == _uris(flagged)


def test_an_unknown_include_value_is_still_refused(copied, lambda_context):  # noqa: F811
    resp = _get(copied, lambda_context, include="externalLocations,nope")
    assert resp["statusCode"] == 400
    assert "nope" in resp["body"] and "externalLocations" in resp["body"]


def test_the_value_is_case_sensitive_like_the_others(copied, lambda_context):  # noqa: F811
    _add_original(copied)
    assert _get(copied, lambda_context, include="externallocations")["statusCode"] == 400


@pytest.mark.parametrize("include", [None, "externalLocations"])
def test_another_tenant_reads_nothing(copied, lambda_context, include):  # noqa: F811
    _add_original(copied)
    resp = _get(copied, lambda_context, include=include, tenant="t-other")
    assert resp["statusCode"] == 404
    assert "gs://" not in resp["body"]

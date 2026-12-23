"""get-asset 1.0.0 — what is read, what is returned, and what is never guessed."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceFailedError,
    ServiceRefusedError,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
_MANIFEST_PATHS = _MANIFEST["connections"]["outputs"][0]["output_schema"]

REPS = [
    {"representationId": "r-src", "purposes": ["source/original"]},
    {"representationId": "r-prx", "purposes": ["proxy/viewing"]},
]


def _asset(asset_id="a1", state="active", reps=None, rev=4):
    return {
        "assetId": asset_id,
        "title": f"Title {asset_id}",
        "assetType": "video",
        "rev": rev,
        "lifecycle": {"state": state, "reason": "x"},
        "representations": REPS if reps is None else reps,
        "relationships": [{"type": "derived", "targetAssetId": "z"}],
    }


class _Assets:
    """The accessor calls get-asset makes, over an in-memory service."""

    def __init__(self, store: dict[str, dict[str, Any]] | None = None):
        self.store = {"a1": _asset()} if store is None else store
        self.metadata = {"a1": {"metadata": {"dc": {"t": 1}, "xmp": {"k": 2}}}}
        self.calls: list[tuple[str, str]] = []

    def _get(self, asset_id):
        if asset_id not in self.store:
            raise ServiceRefusedError("nf", status_code=404, code="NOT_FOUND", details={})
        return self.store[asset_id]

    def list_representations(self, asset_id):
        self.calls.append(("list", asset_id))
        return self._get(asset_id)["representations"]

    def read_asset(self, asset_id):
        self.calls.append(("read", asset_id))
        return self._get(asset_id)

    def read_asset_metadata(self, asset_id):
        self.calls.append(("metadata", asset_id))
        return self.metadata.get(asset_id, {"metadata": {}})

    def get_storage(self, asset_id):
        self.calls.append(("storage", asset_id))
        return {
            "assetId": asset_id,
            "representations": [
                {"representationId": "r-src", "storageClass": "STANDARD"},
                {"representationId": "r-prx", "storageClass": "GLACIER"},
            ],
        }


def _ctx(assets, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_get",
        correlation_id="c1",
        node_id="get-asset",
        version="1.0.0",
        node_run_id="nr-1",
        config=config,
        logger=logging.getLogger("test-get-asset"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.assets = assets
    return ctx


def _run(assets, data=None, *, check=True, **config):
    out = h.handler.__wrapped__(_ctx(assets, **config), NodeInput(data=data or {}))
    if check:
        # A field is absent exactly when its include value was not asked for; with no asset
        # read there is no row to hold any field.
        asked = config.get("include", ["metadata", "representations"])
        absent = [f"assets[].{k}" for k in h.INCLUDES if k not in asked]
        if not out.data["assets"]:
            absent = [p["path"] for p in _MANIFEST_PATHS if p["path"].startswith("assets[].")]
        assert_output_matches_manifest(out.data, _MANIFEST, absent_ok=absent)
    return out


def _calls(assets, kind):
    return [a for k, a in assets.calls if k == kind]


class TestScopeAsset:
    def test_a_bare_asset_id_reads_the_asset_with_the_default_include(self):
        assets = _Assets()
        out = _run(assets, items="a1")
        (row,) = out.data["assets"]
        assert row == {
            "asset_id": "a1",
            "name": "Title a1",
            "media_type": "video",
            "lifecycle_state": "active",
            "rev": 4,
            "metadata": {"dc": {"t": 1}, "xmp": {"k": 2}},
            "representations": REPS,
        }
        assert out.data["items"] == [{"asset_id": "a1"}]
        assert out.data["missing"] == []

    def test_the_subject_asset_is_read_when_items_is_empty(self):
        out = _run(_Assets(), {"assetId": "a1"})
        assert out.data["assets"][0]["asset_id"] == "a1"

    def test_a_trashed_asset_is_returned_with_its_state(self):
        assets = _Assets({"a1": _asset(state="trashed")})
        out = _run(assets, items=["a1"])
        assert out.data["assets"][0]["lifecycle_state"] == "trashed"

    def test_duplicates_in_items_are_read_once(self):
        assets = _Assets()
        out = _run(assets, items=["a1", {"asset_id": "a1", "representation_id": "r-prx"}, "a1"])
        assert _calls(assets, "read") == ["a1"]
        assert len(out.data["assets"]) == 1
        assert out.data["items"] == [{"asset_id": "a1"}]


class TestScopeRepresentations:
    def test_a_purpose_returns_only_the_matching_representations(self):
        assets = _Assets()
        out = _run(assets, items=["a1"], scope="representations", purposes=["proxy/viewing"])
        assert out.data["assets"][0]["representations"] == [REPS[1]]
        assert out.data["items"] == [{"asset_id": "a1", "representation_id": "r-prx"}]

    def test_purposes_that_match_nothing_fail_the_step(self):
        with pytest.raises(NodePermanentError, match="no representation with purposes"):
            _run(_Assets(), items=["a1"], scope="representations", purposes=["sprite"])

    def test_nothing_picked_fails_the_step_and_is_never_all(self):
        with pytest.raises(NodePermanentError, match="never read as 'all'"):
            _run(_Assets(), items=["a1"], scope="representations")

    def test_an_exact_id_wins_and_storage_is_cut_to_it(self):
        assets = _Assets()
        out = _run(
            assets,
            items=["a1"],
            scope="representations",
            representation_ids=["r-src"],
            purposes=["proxy/viewing"],
            include=["storage", "representations"],
        )
        row = out.data["assets"][0]
        assert [r["representationId"] for r in row["representations"]] == ["r-src"]
        assert [r["representationId"] for r in row["storage"]["representations"]] == ["r-src"]

    def test_an_item_naming_a_representation_the_asset_lacks_is_missing(self):
        out = _run(
            _Assets(),
            items=[{"asset_id": "a1", "representation_id": "r-gone"}],
            scope="representations",
        )
        assert out.data["missing"] == [{"asset_id": "a1", "representation_id": "r-gone"}]
        assert out.data["assets"] == [] and out.data["items"] == []

    def test_a_missing_representation_fails_with_fail_when_missing(self):
        with pytest.raises(NodePermanentError, match="a1/r-gone"):
            _run(
                _Assets(),
                items=[{"asset_id": "a1", "representation_id": "r-gone"}],
                scope="representations",
                fail_when_missing=True,
            )


class TestMissingAsset:
    def test_a_missing_asset_is_listed_beside_the_ones_found(self):
        out = _run(_Assets(), items=["a1", "ghost"])
        assert [r["asset_id"] for r in out.data["assets"]] == ["a1"]
        assert out.data["missing"] == [{"asset_id": "ghost"}]
        assert out.data["items"] == [{"asset_id": "a1"}]

    def test_fail_when_missing_fails_the_step(self):
        with pytest.raises(NodePermanentError, match="ghost"):
            _run(_Assets(), items=["a1", "ghost"], fail_when_missing=True)

    def test_other_service_errors_are_not_read_as_missing(self):
        assets = _Assets()
        assets.read_asset = MagicMock(
            side_effect=ServiceFailedError("boom", status_code=503, code="HTTP_503", details={})
        )
        with pytest.raises(ServiceFailedError):
            _run(assets, items=["a1"])


class TestInclude:
    def test_metadata_is_cut_to_the_namespaces_asked(self):
        out = _run(_Assets(), items=["a1"], include=["metadata"], namespaces=["xmp", "none"])
        row = out.data["assets"][0]
        assert row["metadata"] == {"xmp": {"k": 2}}
        assert "representations" not in row

    def test_every_include_value_adds_its_field_and_no_other(self):
        for name in ("metadata", "representations", "relationships", "lifecycle", "storage"):
            assets = _Assets()
            row = _run(assets, items=["a1"], include=[name]).data["assets"][0]
            extra = set(row) - {"asset_id", "name", "media_type", "lifecycle_state", "rev"}
            assert extra == {name}, name

    def test_each_value_reads_only_what_it_needs(self):
        base = _Assets()
        _run(base, items=["a1"], include=["representations", "relationships", "lifecycle"])
        assert _calls(base, "metadata") == [] and _calls(base, "storage") == []
        both = _Assets()
        _run(both, items=["a1"], include=["metadata", "storage"])
        assert _calls(both, "metadata") == ["a1"] and _calls(both, "storage") == ["a1"]

    def test_the_values_come_from_the_service(self):
        row = _run(_Assets(), items=["a1"], include=["relationships", "lifecycle"]).data["assets"][
            0
        ]
        assert row["relationships"] == [{"type": "derived", "targetAssetId": "z"}]
        assert row["lifecycle"] == {"state": "active", "reason": "x"}

    def test_all_values_together_match_the_manifest_with_nothing_excused(self):
        out = _run(_Assets(), items=["a1"], include=list(h.INCLUDES), check=False)
        assert_output_matches_manifest(out.data, _MANIFEST)

    def test_an_unknown_include_value_fails(self):
        with pytest.raises(NodePermanentError, match="include"):
            _run(_Assets(), items=["a1"], include=["versions"])

    def test_a_refused_storage_read_is_permanent_and_a_broken_one_is_retried(self):
        from node_middleware import NodeTransientError

        refused = _Assets()
        refused.get_storage = MagicMock(side_effect=StorageTierRefusedError("no", code="X"))
        with pytest.raises(NodePermanentError):
            _run(refused, items=["a1"], include=["storage"])
        broken = _Assets()
        broken.get_storage = MagicMock(side_effect=RuntimeError("status 500"))
        with pytest.raises(NodeTransientError):
            _run(broken, items=["a1"], include=["storage"])


class TestCap:
    def test_a_hundred_assets_are_read(self):
        ids = [f"a{i}" for i in range(100)]
        assets = _Assets({i: _asset(i) for i in ids})
        out = _run(assets, items=ids, include=["representations"])
        assert len(out.data["assets"]) == 100

    def test_a_hundred_and_one_fail_before_any_read(self):
        ids = [f"a{i}" for i in range(101)]
        assets = _Assets({i: _asset(i) for i in ids})
        with pytest.raises(NodePermanentError, match="at most 100"):
            _run(assets, items=ids)
        assert assets.calls == []


def test_no_items_and_no_subject_fails():
    with pytest.raises(NodePermanentError, match="Nothing to read"):
        _run(_Assets(), {})


def test_no_items_succeeds_empty_when_fail_when_empty_is_off():
    assets = _Assets()
    out = _run(assets, {}, check=False, fail_when_empty=False)
    assert out.data == {"assets": [], "items": [], "missing": []}
    assert assets.calls == []


def test_the_text_false_is_not_on_and_junk_fails():
    out = _run(_Assets(), {}, check=False, fail_when_empty="false")
    assert out.data["assets"] == []
    with pytest.raises(NodePermanentError, match="fail_when_missing must be true or false"):
        _run(_Assets(), {}, check=False, fail_when_missing="perhaps")

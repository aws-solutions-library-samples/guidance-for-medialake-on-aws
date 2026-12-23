"""The Original location's pure rules: its address, its component and its row."""

from __future__ import annotations

import pytest
from domain.original_location import (
    ORIGIN_EXTERNAL,
    is_external,
    key_is_valid,
    merged_location,
    original_location_id,
    original_row,
    original_uri,
    source_component,
    without_external,
)
from domain.storage_roots import Locator, StorageRoot, source_root_id


def _root(provider="gcs", bucket="acme-raw", account="") -> StorageRoot:
    return StorageRoot(
        root_id=source_root_id("c-1"),
        tenant_id="t1",
        locator=Locator(provider=provider, bucket=bucket, region="", account_id=account),
        config_rev=1,
    )


class TestUri:
    def test_google(self):
        assert original_uri(_root().locator, "raw/a b.mxf") == "gs://acme-raw/raw/a b.mxf"

    def test_azure_names_the_account_and_container(self):
        locator = _root("azure-blob", "media", "acmestore").locator
        assert (
            original_uri(locator, "2026/clip.mov")
            == "https://acmestore.blob.core.windows.net/media/2026/clip.mov"
        )

    @pytest.mark.parametrize(
        ("name", "encoded"),
        [
            ("incoming/clip 01.mov", "incoming/clip%2001.mov"),
            ("a#b.mov", "a%23b.mov"),
            ("what?.mov", "what%3F.mov"),
            ("100%.mov", "100%25.mov"),
            ("café/日本.mov", "caf%C3%A9/%E6%97%A5%E6%9C%AC.mov"),
            ("a+b&c=d.mov", "a%2Bb%26c%3Dd.mov"),
            ("plain-name_1.2~x.mov", "plain-name_1.2~x.mov"),
            ("a//b/", "a//b/"),
            ("dir/", "dir/"),
        ],
    )
    def test_azure_encodes_each_segment_of_the_blob_name_and_keeps_the_slashes(self, name, encoded):
        locator = _root("azure-blob", "media", "acmestore").locator

        assert (
            original_uri(locator, name)
            == f"https://acmestore.blob.core.windows.net/media/{encoded}"
        )

    def test_the_azure_address_reads_back_as_the_same_name(self):
        from urllib.parse import unquote, urlsplit

        locator = _root("azure-blob", "media", "acmestore").locator
        name = "été/a b#c?d%e/日本 語.mov"

        path = urlsplit(original_uri(locator, name)).path

        assert unquote(path) == f"/media/{name}"
        assert " " not in path and "#" not in path and "?" not in path

    @pytest.mark.parametrize("name", ["raw/a b.mxf", "a#b?c%d.mov", "café/日本.mov", "a+b.mov"])
    def test_google_keeps_the_raw_name(self, name):
        assert original_uri(_root().locator, name) == f"gs://acme-raw/{name}"

    def test_any_other_provider_uses_its_own_scheme(self):
        assert original_uri(_root("box", "").locator, "files/123") == "box://files/123"


class TestKey:
    @pytest.mark.parametrize("key", ["a", "x" * 1024, "é" * 512])
    def test_one_to_1024_bytes(self, key):
        assert key_is_valid(key)

    @pytest.mark.parametrize("key", ["", "x" * 1025, "é" * 513])
    def test_outside_the_bounds(self, key):
        assert not key_is_valid(key)


class TestSourceComponent:
    REPS = [
        {"representation_id": "rep-proxy", "purposes": ["proxy/viewing"]},
        {"representation_id": "rep-src", "purposes": ["source/original"]},
    ]

    def _loc(self, rep, comp, root, **extra):
        return {"representation_id": rep, "component_id": comp, "root_id": root, **extra}

    def test_the_copy_in_the_callers_own_root_wins(self):
        locations = [
            self._loc("rep-src", "comp-a", "other"),
            self._loc("rep-src", "comp-b", "c-1"),
            self._loc("rep-proxy", "comp-p", "c-1"),
        ]
        assert source_component(locations, self.REPS, connector_id="c-1") == (
            "rep-src",
            "comp-b",
        )

    def test_else_the_first_source_component(self):
        locations = [self._loc("rep-src", "comp-b", "s3c"), self._loc("rep-src", "comp-a", "s3c")]
        assert source_component(locations, self.REPS, connector_id="c-1") == (
            "rep-src",
            "comp-a",
        )

    def test_superseded_originals_and_other_purposes_do_not_count(self):
        locations = [
            self._loc("rep-src", "comp-a", "c-1", storage_status="superseded"),
            self._loc("rep-src", "comp-x", "source:c-1", origin=ORIGIN_EXTERNAL),
            self._loc("rep-proxy", "comp-p", "c-1"),
        ]
        assert source_component(locations, self.REPS, connector_id="c-1") is None


class TestMerge:
    def test_a_report_without_a_version_keeps_the_stored_one_for_the_same_key(self):
        stored = {"key": "k", "version_id": "7", "state": "available"}
        assert merged_location(stored, {"key": "k", "state": "deleted"}) == {
            "key": "k",
            "version_id": "7",
            "state": "deleted",
        }

    def test_a_new_key_drops_the_old_version(self):
        stored = {"key": "k", "version_id": "7", "state": "available"}
        assert merged_location(stored, {"key": "k2", "state": "available"}) == {
            "key": "k2",
            "state": "available",
        }

    def test_a_new_version_replaces_the_old(self):
        stored = {"key": "k", "version_id": "7", "state": "available"}
        merged = merged_location(stored, {"key": "k", "version_id": "8", "state": "available"})
        assert merged["version_id"] == "8"


class TestRow:
    def _row(self, removed=False, **location):
        return original_row(
            _root(),
            representation_id="rep-src",
            component_id="comp-a",
            location={"key": "raw/clip.mxf", "state": "available", **location},
            removed_at_source=removed,
            now_iso="2026-12-19T00:00:00Z",
        )

    def test_the_row_names_the_source_root(self):
        row = self._row(version_id="1734561234567890")
        assert row["origin"] == ORIGIN_EXTERNAL and is_external(row)
        assert row["root_id"] == "source:c-1" and row["provider"] == "gcs"
        assert row["uri"] == "gs://acme-raw/raw/clip.mxf"
        assert row["object_version_id"] == "1734561234567890"
        assert row["storage_status"] == "available"
        assert row["location_id"] == original_location_id("comp-a", "source:c-1")

    def test_removed_at_source_or_a_deleted_state_is_deleted(self):
        assert self._row(removed=True)["storage_status"] == "deleted"
        assert self._row(state="deleted")["storage_status"] == "deleted"

    def test_a_moved_key_keeps_the_row_id(self):
        assert self._row()["location_id"] == self._row(key="moved")["location_id"]

    def test_without_external_drops_only_originals(self):
        copy = {"origin": "connector", "uri": "s3://b/k"}
        assert without_external([copy, self._row()]) == [copy]

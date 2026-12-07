"""The API's mirror of the worker's key filter, and prefix overlap on one bucket."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from connectors.domain.prefix_scope import matches_prefix_filter, prefixes_overlap

_WORKER_FILTER = (
    Path(__file__).resolve().parents[4]
    / "extensions"
    / "connectors"
    / "s3"
    / "1.0.0"
    / "src"
    / "prefix_filter.py"
)


def _worker_matches():
    spec = importlib.util.spec_from_file_location("s3_worker_prefix_filter", _WORKER_FILTER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.matches_prefix_filter


class TestMatchesPrefixFilter:
    def test_no_filter_ingests_everything(self) -> None:
        assert matches_prefix_filter("any/key.mp4", None)
        assert matches_prefix_filter("any/key.mp4", {})

    def test_an_include_prefix_scopes_ingestion(self) -> None:
        f = {"include": ["media/"], "exclude": []}
        assert matches_prefix_filter("media/a.mp4", f)
        assert not matches_prefix_filter("other/a.mp4", f)

    def test_exclude_wins(self) -> None:
        f = {"include": ["media/"], "exclude": ["media/tmp/", "*.partial"]}
        assert matches_prefix_filter("media/a.mp4", f)
        assert not matches_prefix_filter("media/tmp/a.mp4", f)
        assert not matches_prefix_filter("media/a.partial", f)

    def test_blank_patterns_are_ignored(self) -> None:
        assert matches_prefix_filter("a.mp4", {"include": [" "], "exclude": [""]})

    def test_globs_are_case_sensitive(self) -> None:
        assert not matches_prefix_filter("a.jpg", {"include": ["*.JPG"]})

    @pytest.mark.parametrize(
        ("key", "prefix_filter"),
        [
            ("media/a.mp4", {"include": ["media/"]}),
            ("media/tmp/a.mp4", {"include": ["media/"], "exclude": ["media/tmp/"]}),
            ("raw/clip.mp4", {"include": ["raw/*"]}),
            ("rawother/clip.mp4", {"include": ["raw/*"]}),
            ("a.JPG", {"exclude": ["*.jpg"]}),
            ("any.mp4", {"include": [""], "exclude": ["  "]}),
            ("x.mp4", {"include": "media/"}),
            ("x.mp4", None),
        ],
    )
    def test_it_agrees_with_the_worker(self, key, prefix_filter) -> None:
        """The Explorer's registration status must say what the worker does."""
        assert matches_prefix_filter(key, prefix_filter) == _worker_matches()(key, prefix_filter)


class TestPrefixesOverlap:
    @pytest.mark.parametrize(
        ("a", "b", "overlap"),
        [
            ("", "media/", True),  # the root overlaps everything
            ("media", "media/", True),  # a trailing slash is the same prefix
            ("/media/", "media/clips/", True),  # one inside the other
            ("media/", "archive/", False),
            ("media/a", "media/ab", False),  # a prefix is a folder, not a string prefix
        ],
    )
    def test_two_prefixes_on_one_bucket(self, a, b, overlap) -> None:
        assert prefixes_overlap(a, b) is overlap
        assert prefixes_overlap(b, a) is overlap

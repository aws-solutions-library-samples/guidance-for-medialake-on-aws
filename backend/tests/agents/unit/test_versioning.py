"""Version labels sort numerically whatever their shape, and never raise."""

from __future__ import annotations

from domain.versioning import version_sort_key


def _newest_first(labels):
    return sorted(labels, key=version_sort_key, reverse=True)


def test_integer_versions_sort_numerically():
    assert _newest_first(["1", "10", "2", "9"]) == ["10", "9", "2", "1"]


def test_semver_versions_sort_numerically():
    assert _newest_first(["1.0.0", "1.10.0", "1.2.0", "2.0.0"]) == [
        "2.0.0",
        "1.10.0",
        "1.2.0",
        "1.0.0",
    ]


def test_a_prerelease_sorts_below_its_release():
    assert _newest_first(["1.0.0-beta", "1.0.0"]) == ["1.0.0", "1.0.0-beta"]


def test_an_unexpected_label_sorts_last_and_does_not_raise():
    assert _newest_first(["latest", "3", "1.0.0", ""]) == ["3", "1.0.0", "latest", ""]

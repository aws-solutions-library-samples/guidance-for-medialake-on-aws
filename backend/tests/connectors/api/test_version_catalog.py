"""Regression tests for connector version-catalog "latest" selection.

Background: the multi-version connector build registers every retained version
(e.g. 3.0.0, 2.0.0, 1.1.0) in a single deployment. Each catalog item's
``GSI1SK`` is ``RELEASED#<release day>#<version>``; the day comes from release.yaml,
wall-clock time. Built in parallel, those timestamps are near-identical and
their ordering does not track semver — a deploy can give 2.0.0 a
*higher* ``RELEASED#`` timestamp than 3.0.0.

``get_latest_version`` previously returned the highest ``GSI1SK`` (most recently
built), so it would have advertised 2.0.0 as "latest" and provisioned new
connectors with an older version. The fix selects the highest *semantic version*
regardless of build time. These tests lock that behavior in.
"""

from __future__ import annotations

from typing import Any

import pytest

from connectors.api.repository import ConnectorRepository, _parse_connector_semver


def _catalog_item(version: str, released: str) -> dict[str, Any]:
    """Build a full DynamoDB version-catalog item for connector type ``s3``."""
    return {
        "PK": "VERSION",
        "SK": f"s3#{version}",
        "GSI1PK": "TYPE#s3",
        "GSI1SK": f"RELEASED#{released}#{version}",
        "connector_type": "s3",
        "version": version,
        "release_date": released,
        "status": "available",
        "s3_location": f"s3://bucket/connectors/s3/{version}/handler.zip",
        "s3_bucket": "bucket",
        "s3_key": f"connectors/s3/{version}/handler.zip",
        "s3_hash": "sha256:deadbeef",
    }


class _FakeVersionTable:
    """Minimal stand-in for the DynamoDB version table.

    ``pages`` is a list of query responses returned in order; pagination is
    driven by a ``LastEvaluatedKey`` present on every page except the last.
    """

    def __init__(self, pages: list[list[dict[str, Any]]]) -> None:
        self._pages = pages
        self.query_calls: list[dict[str, Any]] = []

    def query(self, **kwargs: Any) -> dict[str, Any]:
        self.query_calls.append(kwargs)
        # Page index is the number of calls made minus this one.
        idx = len(self.query_calls) - 1
        items = self._pages[idx] if idx < len(self._pages) else []
        resp: dict[str, Any] = {"Items": items}
        if idx < len(self._pages) - 1:
            resp["LastEvaluatedKey"] = {"PK": "VERSION", "SK": items[-1]["SK"]}
        return resp


def _repo_with(pages: list[list[dict[str, Any]]]) -> tuple[ConnectorRepository, _FakeVersionTable]:
    repo = ConnectorRepository(
        connectors_table_name="test-connectors",
        version_table_name="test-versions",
    )
    fake = _FakeVersionTable(pages)
    repo._version_table = fake  # type: ignore[assignment]
    return repo, fake


class TestParseConnectorSemver:
    def test_standard(self) -> None:
        assert _parse_connector_semver("3.0.0") == (3, 0, 0)

    def test_leading_v_and_missing_parts(self) -> None:
        assert _parse_connector_semver("v2.1") == (2, 1, 0)
        assert _parse_connector_semver("1") == (1, 0, 0)

    def test_ordering_is_numeric_not_lexical(self) -> None:
        # Lexically "10.0.0" < "2.0.0"; numerically 10 > 2.
        assert _parse_connector_semver("10.0.0") > _parse_connector_semver("2.0.0")

    @pytest.mark.parametrize("bad", ["", "garbage", "1.x.0", "v"])
    def test_unparseable_sorts_lowest(self, bad: str) -> None:
        assert _parse_connector_semver(bad) == (-1, -1, -1)


class TestGetLatestVersion:
    def test_picks_highest_semver_not_newest_build(self) -> None:
        # 2.0.0 has the HIGHEST RELEASED# timestamp,
        # but 3.0.0 is the highest semver and must win.
        pages = [
            [
                _catalog_item("1.1.0", "2026-06-26T22:00:10Z"),
                _catalog_item("3.0.0", "2026-06-26T22:00:10Z"),
                _catalog_item("2.0.0", "2026-06-26T22:00:11Z"),
            ]
        ]
        repo, fake = _repo_with(pages)

        latest = repo.get_latest_version("s3")

        assert latest is not None
        assert latest.version == "3.0.0"
        # The query must NOT rely on GSI1SK ordering (no descending Limit=1 trick).
        first_call = fake.query_calls[0]
        assert first_call.get("ScanIndexForward") is None
        assert "Limit" not in first_call

    def test_paginates_across_pages(self) -> None:
        # Highest semver lives on the second page; pagination must reach it.
        pages = [
            [
                _catalog_item("1.0.0", "2026-06-26T22:00:09Z"),
                _catalog_item("1.1.0", "2026-06-26T22:00:10Z"),
            ],
            [
                _catalog_item("2.0.0", "2026-06-26T22:00:11Z"),
                _catalog_item("3.0.0", "2026-06-26T22:00:10Z"),
            ],
        ]
        repo, fake = _repo_with(pages)

        latest = repo.get_latest_version("s3")

        assert latest is not None
        assert latest.version == "3.0.0"
        assert len(fake.query_calls) == 2
        assert "ExclusiveStartKey" in fake.query_calls[1]

    def test_returns_none_when_catalog_empty(self) -> None:
        repo, _ = _repo_with([[]])
        assert repo.get_latest_version("s3") is None

    def test_single_version(self) -> None:
        repo, _ = _repo_with([[_catalog_item("3.0.0", "2026-06-26T22:00:10Z")]])
        latest = repo.get_latest_version("s3")
        assert latest is not None
        assert latest.version == "3.0.0"


class TestTheTemplateComesBackAsJson:
    """DynamoDB returns every number as ``Decimal``, the template's declared defaults
    and bounds included. A ``Decimal`` default is not a JSON Schema integer, so a
    declaration read from a raw row would refuse its own defaults (found live: TAMS
    3.4.0's catalog entry served ``"segmentDurationSeconds": "3600"``)."""

    def test_declared_numbers_are_json_numbers(self) -> None:
        from decimal import Decimal

        from connectors.domain.declaration import declaration_of

        item = {
            **_catalog_item("3.4.0", "2026-10-19"),
            "connector_type": "tams",
            "template": {
                "parameters": [
                    {
                        "name": "windowSeconds",
                        "type": "number",
                        "label": "Window",
                        "integer": True,
                        "min": Decimal("10"),
                        "max": Decimal("600"),
                        "default": Decimal("60"),
                    },
                    {
                        "name": "tolerance",
                        "type": "number",
                        "label": "T",
                        "default": Decimal("0.5"),
                    },
                ],
                "capabilities": ["poll"],
            },
        }
        repo, _ = _repo_with([[item]])

        entry = repo.get_latest_version("tams")

        assert entry is not None
        default = entry.template["parameters"][0]["default"]
        assert (default, type(default)) == (60, int)
        assert entry.template["parameters"][1]["default"] == 0.5
        declaration = declaration_of(entry.template)
        assert declaration.validate_config({}) == {"windowSeconds": 60, "tolerance": 0.5}

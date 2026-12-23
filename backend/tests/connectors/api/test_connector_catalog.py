"""The connector catalog the create wizard reads.

* ``list_latest_versions`` is the newest available version of every connector type.
* Catalog rows come back from DynamoDB with ``Decimal`` numbers; they are converted
  once at read, or a declaration would refuse its own defaults.
* ``GET /connectors/catalog`` serves each type's newest version with its declared
  settings, capabilities and generated schemas.
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from connectors.api.models import VersionCatalogEntry
from connectors.api.repository import ConnectorRepository
from tests._support.connector_templates import template as shipped_template

_REPO_ROOT = Path(__file__).resolve().parents[4]
_CONNECTORS_API = _REPO_ROOT / "backend" / "src" / "connectors" / "api"
_SHARED_UTILITIES = _REPO_ROOT / "layers" / "shared-utilities" / "python"


def _row(connector_type: str, version: str, *, status: str = "available", template=None) -> dict:
    return {
        "PK": "VERSION",
        "SK": f"{connector_type}#{version}",
        "connector_type": connector_type,
        "version": version,
        "release_date": "2026-10-14T00:00:00Z",
        "status": status,
        "s3_location": "s3://b/k",
        "s3_bucket": "b",
        "s3_key": "k",
        "s3_hash": "sha256:x",
        "template": template or {},
    }


class _Pages:
    def __init__(self, pages: list[list[dict]]) -> None:
        self.pages = pages
        self.calls: list[dict] = []

    def query(self, **kwargs: Any) -> dict:
        self.calls.append(kwargs)
        index = len(self.calls) - 1
        response: dict[str, Any] = {"Items": self.pages[index]}
        if index < len(self.pages) - 1:
            response["LastEvaluatedKey"] = {"k": index}
        return response

    def get_item(self, **_kwargs: Any) -> dict:
        return {"Item": self.pages[0][0]}


def _repo(pages: list[list[dict]]) -> ConnectorRepository:
    repo = ConnectorRepository(connectors_table_name="c", version_table_name="v")
    repo._version_table = _Pages(pages)  # type: ignore[assignment]
    return repo


class TestListLatestVersions:
    def test_the_highest_available_semver_of_each_type(self) -> None:
        repo = _repo(
            [
                [
                    _row("s3", "3.3.0"),
                    _row("other", "1.0.0"),
                    _row("s3", "3.10.0", status="deprecated"),
                ],
                [_row("s3", "3.4.0"), _row("s3", "10.0.0", status="deprecated")],
            ]
        )
        latest = repo.list_latest_versions()
        assert [(e.connector_type, e.version) for e in latest] == [
            ("other", "1.0.0"),
            ("s3", "3.4.0"),
        ]
        assert len(repo._version_table.calls) == 2

    def test_the_latest_version_of_a_type_is_never_an_unavailable_one(self) -> None:
        repo = _repo([[_row("s3", "3.4.0"), _row("s3", "4.0.0", status="deprecated")]])
        assert repo.get_latest_version("s3").version == "3.4.0"


class TestCatalogNumbersAreNative:
    TEMPLATE = {
        "parameters": [
            {
                "name": "maxConcurrency",
                "type": "number",
                "integer": True,
                "label": "Max",
                "default": Decimal("10"),
                "min": Decimal("1"),
            },
            {"name": "ratio", "type": "number", "label": "Ratio", "default": Decimal("0.5")},
        ],
        "capabilities": [],
    }

    def test_a_read_row_carries_json_numbers(self) -> None:
        repo = _repo([[_row("s3", "4.0.0", template=self.TEMPLATE)]])
        entry = repo.get_version_from_catalog("s3", "4.0.0")
        first, second = entry.template["parameters"]
        assert first["default"] == 10 and isinstance(first["default"], int)
        assert second["default"] == 0.5 and isinstance(second["default"], float)

    def test_a_declaration_accepts_its_own_defaults(self) -> None:
        from connectors.domain.declaration import declaration_of

        repo = _repo([[_row("s3", "4.0.0", template=self.TEMPLATE)]])
        entry = repo.get_latest_version("s3")
        assert declaration_of(entry.template).validate_config({}) == {
            "maxConcurrency": 10,
            "ratio": 0.5,
        }


class _FakeApp:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Any] = {}

    def get(self, path):
        def decorator(function):
            self.routes[("GET", path)] = function
            return function

        return decorator


@pytest.fixture
def routes(monkeypatch):
    for path in (str(_SHARED_UTILITIES), str(_CONNECTORS_API)):
        monkeypatch.syspath_prepend(path)
    repository = MagicMock()
    handler = SimpleNamespace(
        app=_FakeApp(),
        logger=MagicMock(),
        metrics=MagicMock(),
        repository=repository,
        tracer=SimpleNamespace(capture_method=lambda function: function),
    )
    monkeypatch.setitem(sys.modules, "handler", handler)
    sys.modules.pop("routes.manage_catalog", None)
    sys.modules.pop("routes", None)

    from routes import manage_catalog

    monkeypatch.setattr(
        manage_catalog, "get_current_context", lambda: SimpleNamespace(tenant_id="t-1")
    )
    return SimpleNamespace(module=manage_catalog, repository=repository)


def _entry(connector_type: str, version: str, template: dict) -> VersionCatalogEntry:
    return VersionCatalogEntry(
        **{
            k: v
            for k, v in _row(connector_type, version, template=template).items()
            if k not in {"PK", "SK"}
        }
    )


def _data(response) -> Any:
    return json.loads(response.body)["data"]


class TestTheCatalogRoute:
    def test_the_tile_label_is_the_templates_display_name(self, routes) -> None:
        """The catalog is the only source of a type's label: the wizard shows what the
        template says, and the frontend keeps no per-type copy."""
        routes.repository.list_latest_versions.return_value = [
            _entry("s3", "1.0.0", shipped_template("s3", "1.0.0")),
            _entry("tams", "1.0.0", shipped_template("tams", "1.0.0")),
        ]
        items = _data(routes.module.list_connector_types())["items"]
        assert [(i["connectorType"], i["displayName"], i["description"]) for i in items] == [
            ("s3", "Amazon S3", "Connect to an Amazon S3 bucket"),
            (
                "tams",
                "TAMS media store",
                "Watch the sources of a Time-addressable Media Store, live and on demand",
            ),
        ]

    def test_an_undeclared_type_is_a_tile_with_no_settings(self, routes) -> None:
        routes.repository.list_latest_versions.return_value = [
            _entry("s3", "1.0.0", {"name": "s3-connector", "description": "S3"}),
        ]
        assert _data(routes.module.list_connector_types())["items"] == [
            {
                "connectorType": "s3",
                "version": "1.0.0",
                "name": "s3-connector",
                # No display_name: the package name stands in.
                "displayName": "s3-connector",
                "description": "S3",
                "releaseDate": "2026-10-14T00:00:00Z",
                "declared": False,
                "parameters": [],
                "sourceParameters": [],
                "capabilities": [],
                "immutableParameters": [],
                "configSchema": None,
                "sourceConfigSchema": None,
                "defaults": {},
                "sourceDefaults": {},
                "landingBucket": None,
                "sourceStorage": None,
                "setup": None,
            }
        ]

    def test_a_declared_type_carries_its_settings_and_schemas(self, routes) -> None:
        """The wizard renders a type's settings from this, so no frontend code is
        written per connector type."""
        routes.repository.list_latest_versions.return_value = [
            _entry(
                "example",
                "1.0.0",
                {
                    "name": "example-connector",
                    "parameters": [
                        {"name": "integration", "type": "integration_reference", "label": "Store"}
                    ],
                    "capabilities": ["browse"],
                },
            )
        ]
        [item] = _data(routes.module.list_connector_types())["items"]
        assert item["declared"] is True
        assert item["capabilities"] == ["browse"]
        assert item["parameters"] == [
            {
                "name": "integration",
                "type": "integration_reference",
                "label": "Store",
                "required": False,
            }
        ]
        assert item["configSchema"]["properties"]["integration"] == {"type": "string"}
        assert item["sourceConfigSchema"] == {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }

    def test_parameters_read_like_a_node_manifest_and_values_stay_verbatim(self, routes) -> None:
        """Descriptor keys are camelCased, as the node API serves them, so one form
        renders both; schemas and defaults are user data and keep their keys."""
        routes.repository.list_latest_versions.return_value = [
            _entry(
                "example",
                "1.0.0",
                {
                    "parameters": [
                        {
                            "name": "bucket",
                            "type": "select",
                            "label": "Bucket",
                            "options_source": "api:/things?fields=name,name",
                        },
                        {
                            "name": "labels",
                            "type": "keyvalue",
                            "label": "Labels",
                            "default": {"cost_centre": "media"},
                        },
                    ],
                    "capabilities": [],
                    "immutable_parameters": ["bucket"],
                },
            )
        ]
        [item] = _data(routes.module.list_connector_types())["items"]
        bucket, labels = item["parameters"]
        assert bucket["optionsSource"] == "api:/things?fields=name,name"
        assert labels["default"] == {"cost_centre": "media"}
        assert item["configSchema"]["properties"]["labels"]["default"] == {"cost_centre": "media"}
        assert item["immutableParameters"] == ["bucket"]

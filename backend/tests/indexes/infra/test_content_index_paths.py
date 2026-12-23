"""``GET /indexes/content-indexes/{family}/paths``: per-path readiness from the reconcile row.

The answer comes from the reconciler's own ``CONTENTINDEX`` row, so each state is built by
writing the row the reconciler would have written: ``ready`` is applied, ``pending`` and
``backfilling`` are pending, and a pending path under a recorded refusal is failed with its
reason. No search client is created anywhere on the read.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType
from unittest.mock import MagicMock, patch

import boto3
import pytest
from infra import content_index_paths as readiness
from moto import mock_aws

from shared_utilities.content_index_store import DynamoContentIndexStore
from shared_utilities.content_mapping import Family
from shared_utilities.exceptions import NotFoundError, ValidationError
from shared_utilities.tenant_index import (
    BackfillFailure,
    ContentIndexRow,
    IndexState,
    PathState,
)

TABLE = "test-config-table"
TENANT = "tnt_0123456789abcdef"
OTHER = "tnt_fedcba9876543210"
NS = "custom.rights"


def _table() -> None:
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _row(tenant: str = TENANT, family: Family = Family.ASSETS, **fields) -> None:
    paths = {f"metadata.{k}": v for k, v in fields.pop("paths", {}).items()}
    DynamoContentIndexStore(TABLE, family).put(
        ContentIndexRow(
            tenant=tenant,
            state=fields.pop("state", IndexState.ACTIVE),
            paths=MappingProxyType(paths),
            ledger_revisions=MappingProxyType(fields.pop("ledger", {NS: 3})),
            last_run_at="2026-12-01T00:00:00Z",
            **fields,
        )
    )


def _ctx(tenant: str = TENANT) -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = tenant
    ctx.user_id = "u-test"
    return ctx


@mock_aws
class TestPathReadiness:
    def test_a_ready_path_is_applied(self) -> None:
        _table()
        _row(paths={f"{NS}.title": PathState.READY})
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None
        assert out["paths"] == {"title": {"state": "applied"}}
        assert out["revision"] == 3
        assert out["indexState"] == "active"

    def test_pending_and_backfilling_paths_are_pending(self) -> None:
        _table()
        _row(
            paths={
                f"{NS}.region": PathState.PENDING,
                f"{NS}.title": PathState.BACKFILLING,
            }
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None
        assert {k: v["state"] for k, v in out["paths"].items()} == {
            "region": "pending",
            "title": "pending",
        }

    def test_a_refused_namespace_fails_its_pending_paths_with_the_recorded_reason(self) -> None:
        _table()
        _row(
            state=IndexState.REFUSED_CAPACITY,
            paths={f"{NS}.region": PathState.PENDING, f"{NS}.title": PathState.READY},
            error=f"other.ns: nope; {NS}: Limit of total fields [1000] has been exceeded",
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None
        assert out["paths"]["region"] == {
            "state": "failed",
            "reason": "Limit of total fields [1000] has been exceeded",
        }
        # A path that finished stays applied beside a refused one.
        assert out["paths"]["title"] == {"state": "applied"}

    def test_a_refusal_of_another_namespace_does_not_fail_this_one(self) -> None:
        _table()
        _row(paths={f"{NS}.region": PathState.PENDING}, error="other.ns: Limit of total fields")
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None and out["paths"]["region"]["state"] == "pending"

    def test_a_catalog_outage_is_a_retry_and_not_a_failure(self) -> None:
        _table()
        _row(
            state=IndexState.PENDING_SCHEMAS,
            paths={f"{NS}.region": PathState.PENDING},
            error="schemas: the schema service could not answer",
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None and out["paths"]["region"]["state"] == "pending"

    def test_a_capacity_refusal_of_the_index_fails_every_pending_path(self) -> None:
        _table()
        _row(
            state=IndexState.REFUSED_CAPACITY,
            paths={f"{NS}.region": PathState.PENDING},
            error="capacity: the cluster is at its shard margin for assets",
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None
        assert out["paths"]["region"]["state"] == "failed"
        assert out["paths"]["region"]["reason"].startswith("capacity:")

    def test_only_this_namespace_and_never_a_retired_path_is_listed(self) -> None:
        _table()
        _row(
            paths={
                f"{NS}.title": PathState.READY,
                f"{NS}.gone": PathState.RETIRED,
                "custom.other.title": PathState.READY,
                f"{NS}x.title": PathState.READY,
            }
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None and list(out["paths"]) == ["title"]

    def test_a_namespace_the_row_has_not_seen_has_no_paths_and_no_revision(self) -> None:
        _table()
        _row(ledger={})
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None and out["paths"] == {} and out["revision"] is None

    def test_no_row_and_another_tenants_row_answer_none(self) -> None:
        _table()
        _row(tenant=OTHER, paths={f"{NS}.title": PathState.READY})
        assert readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS) is None
        assert readiness.path_readiness(TABLE, "t-test", Family.ASSETS, NS) is None


@mock_aws
class TestFailingBackfill:
    def _backfilling(self, count: int):
        _table()
        _row(
            paths={f"{NS}.title": PathState.BACKFILLING, f"{NS}.region": PathState.READY},
            backfill_failures=MappingProxyType(
                {NS: BackfillFailure(count=count, error="boom: shard failure", at="t")}
            ),
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None
        return out["paths"]

    def test_one_failed_run_is_still_pending_so_the_screen_does_not_flip(self) -> None:
        paths = self._backfilling(1)
        assert paths["title"] == {"state": "pending"}

    def test_consecutive_failed_runs_fail_the_backfilling_paths_with_the_reason(self) -> None:
        paths = self._backfilling(2)
        assert paths["title"] == {"state": "failed", "reason": "boom: shard failure"}
        # A path that already finished stays applied.
        assert paths["region"] == {"state": "applied"}

    def test_another_namespaces_failing_backfill_does_not_fail_this_one(self) -> None:
        _table()
        _row(
            paths={f"{NS}.title": PathState.BACKFILLING},
            backfill_failures=MappingProxyType(
                {"other.ns": BackfillFailure(count=5, error="x", at="t")}
            ),
        )
        out = readiness.path_readiness(TABLE, TENANT, Family.ASSETS, NS)
        assert out is not None and out["paths"]["title"]["state"] == "pending"


@mock_aws
class TestRoute:
    def _call(self, family: str, params: dict | None, tenant: str = TENANT):
        import api.routes.get_content_index_paths as m

        m.app.current_event = MagicMock(query_string_parameters=params)
        with patch.object(m, "get_current_context", return_value=_ctx(tenant)):
            return m.get_content_index_paths(family)

    def test_returns_the_readiness_in_the_data_envelope(self) -> None:
        _table()
        _row(paths={f"{NS}.title": PathState.READY, f"{NS}.region": PathState.PENDING})
        response = self._call("assets", {"namespace": NS})
        body = json.loads(response.body)
        assert response.status_code == 200
        assert body["data"]["paths"]["title"] == {"state": "applied"}
        assert body["data"]["paths"]["region"] == {"state": "pending"}
        assert body["data"]["family"] == "assets"

    def test_a_namespace_is_required(self) -> None:
        _table()
        with pytest.raises(ValidationError):
            self._call("assets", {})

    @pytest.mark.parametrize("family", ["vectors", "nonsense"])
    def test_only_the_block_mapped_families_answer(self, family: str) -> None:
        _table()
        with pytest.raises(NotFoundError):
            self._call(family, {"namespace": NS})

    def test_a_tenant_without_a_row_is_404(self) -> None:
        _table()
        with pytest.raises(NotFoundError):
            self._call("entities", {"namespace": NS})

    def test_the_read_reaches_no_search_cluster(self) -> None:
        """The modules on the read path import no search client and read no endpoint."""
        import api.routes.get_content_index_paths as route

        for module in (route, readiness):
            source = Path(module.__file__).read_text()
            assert "opensearch" not in source.lower(), module.__name__

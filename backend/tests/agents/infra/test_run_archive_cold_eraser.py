"""TenantColdEraser tests: the per-tenant cold-tier DELETE.

``ColdStore`` has no tenant-delete, so the deprovision cascade runs one Athena
``DELETE ... WHERE tenant_id = <literal>`` per cold table, the same way
``run_archive_purge`` runs its by-age DELETE — identifiers validated, the tenant
id a validated/quoted literal (never a bound ``?``, which Athena evaluates as an
expression). A fake Athena client captures the SQL and the poll loop.
"""

from __future__ import annotations

import infra.run_archive as ra  # noqa: E402
import pytest


class _FakeAthena:
    """Captures the DELETE and reports a terminal state."""

    def __init__(self, state="SUCCEEDED"):
        self.sql = None
        self.workgroup = None
        self._state = state

    def start_query_execution(self, *, QueryString, WorkGroup):  # noqa: N803
        self.sql = QueryString
        self.workgroup = WorkGroup
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        return {"QueryExecution": {"Status": {"State": self._state, "StateChangeReason": "r"}}}


def _eraser(athena, **overrides):
    kwargs = {
        "database": "agents_runs",
        "table": "runs",
        "workgroup": "wg-1",
        "catalog": "s3tablescatalog/ml4-cold",
        "athena_client": athena,
        "poll_interval_s": 0,
        "timeout_s": 5,
    }
    kwargs.update(overrides)
    return ra.TenantColdEraser(**kwargs)


def test_delete_tenant_runs_a_quoted_literal_delete():
    athena = _FakeAthena()
    _eraser(athena).delete_tenant("t-1")
    # The tenant id is a validated, quoted literal — NOT a bound parameter.
    assert athena.sql == (
        'DELETE FROM "s3tablescatalog/ml4-cold"."agents_runs"."runs" WHERE "tenant_id" = \'t-1\''
    )
    assert athena.workgroup == "wg-1"


def test_delete_tenant_doubles_single_quotes_in_the_literal():
    """A tenant id with a quote is escaped (quote-doubled), not injected."""
    athena = _FakeAthena()
    _eraser(athena).delete_tenant("t'1")
    assert "WHERE \"tenant_id\" = 't''1'" in athena.sql


def test_delete_tenant_raises_on_non_success():
    athena = _FakeAthena(state="FAILED")
    from shared_utilities.cold_store import ColdStoreError

    with pytest.raises(ColdStoreError):
        _eraser(athena).delete_tenant("t-1")


def test_delete_tenant_refuses_empty_tenant():
    athena = _FakeAthena()
    with pytest.raises(ValueError):
        _eraser(athena).delete_tenant("")


def test_constructor_validates_identifiers():
    athena = _FakeAthena()
    with pytest.raises(ValueError):
        _eraser(athena, table='runs"; DROP')  # not a plain identifier
    with pytest.raises(ValueError):
        _eraser(athena, workgroup="")


def test_cost_cold_table_delete():
    """The same eraser serves the cost cold tier (different db/table)."""
    athena = _FakeAthena()
    _eraser(athena, database="agents_cost", table="cost_facts").delete_tenant("t-9")
    assert '"agents_cost"."cost_facts"' in athena.sql
    assert "WHERE \"tenant_id\" = 't-9'" in athena.sql

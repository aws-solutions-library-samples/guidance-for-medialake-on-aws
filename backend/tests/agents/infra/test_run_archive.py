"""TenantRunEraser / memory retention tests."""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402
import infra.memory_gateway as mg  # noqa: E402
import infra.run_archive as archive  # noqa: E402
import infra.run_store as rs  # noqa: E402


def test_tenant_eraser_writes_marker_and_deletes_prefix(aws):
    from conftest import FixedClock

    run_repo = fr.RunRepository(table=aws["agents_table"])
    store = rs.RunStore(s3_client=aws["s3"])
    # seed two run-store objects for the tenant
    aws["s3"].put_object(
        Bucket="test-agent-runs", Key="agent-runs/t-1/run-1/model-calls/0/request.json", Body=b"a"
    )
    aws["s3"].put_object(
        Bucket="test-agent-runs", Key="agent-runs/t-1/run-2/model-calls/0/request.json", Body=b"b"
    )
    eraser = archive.TenantRunEraser(run_repository=run_repo, run_store=store, clock=FixedClock())
    result = eraser.erase_tenant("t-1")
    assert result["marker"] is True
    assert result["objects_deleted"] == 2
    # marker stands, so the archiver will now skip the tenant
    assert run_repo.erased_marker("t-1") is not None
    # prefix is empty
    listed = aws["s3"].list_objects_v2(Bucket="test-agent-runs", Prefix="agent-runs/t-1/")
    assert listed.get("KeyCount", 0) == 0


def test_memory_session_retention_bounds_T2(monkeypatch):
    monkeypatch.delenv("SESSION_RETENTION_DAYS", raising=False)
    assert mg.session_retention_days() == 90
    monkeypatch.setenv("SESSION_RETENTION_DAYS", "30")
    assert mg.session_retention_days() == 30
    # clamped into bounds 7..365
    monkeypatch.setenv("SESSION_RETENTION_DAYS", "3")
    assert mg.session_retention_days() == 7
    monkeypatch.setenv("SESSION_RETENTION_DAYS", "900")
    assert mg.session_retention_days() == 365
    monkeypatch.setenv("SESSION_RETENTION_DAYS", "not-a-number")
    assert mg.session_retention_days() == 90
    # the gateway property reflects it
    gw = mg.MemoryGateway(memory_id="mem-1", region="us-east-1")
    monkeypatch.setenv("SESSION_RETENTION_DAYS", "120")
    assert gw.session_retention_days == 120

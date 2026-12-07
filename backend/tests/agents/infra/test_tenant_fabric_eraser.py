"""TenantFabricEraser tests.

The eraser must delete EVERY Fabric row of one tenant and NOTHING of another.
It enumerates each kind through a tenant-scoped Query (never a scan): runs via
the tenant run list, sessions via the tenant session index, and the tenant /
registry / user partitions directly. The ``ERASED#`` marker is written first and
preserved. ``actors`` enumerates the tenant's (user, agent) actors for.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402


def _run(repo, tenant_id, run_id, actor_id="u-1"):
    from domain.models import Run, RunKind, RunStatus

    repo.put(
        Run(
            run_id=run_id,
            tenant_id=tenant_id,
            kind=RunKind.CHAT,
            status=RunStatus.COMPLETED,
            actor={"type": "user", "id": actor_id, "on_behalf_of": None},
            root_run_id=run_id,
            root_run_kind=RunKind.CHAT,
            depth=0,
            remaining_delegation_depth=3,
            policy_snapshot_id="ps-1",
            cap={"permissions": None, "source": "none"},
            teams={"team_ids": [], "source": "token-claim", "taken_at": "2026-10-25T00:00:00Z"},
            memory_enabled=True,
            trace_id="tr",
            correlation_id="c",
            expires_at="2026-10-25T09:00:00Z",
            started_at="2026-10-25T00:00:00Z",
        )
    )


def _session(repo, tenant_id, session_id, user_id="u-1", agent_id="a-1"):
    from domain.models import FabricSession

    repo.put(
        FabricSession(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            agent_id=agent_id,
            title="t",
            created_at="2026-10-25T00:00:00Z",
            updated_at="2026-10-25T00:00:00Z",
        )
    )


def _msg(table, tenant_id, session_id, seq):
    from shared_utilities.tenant_keys import message_keys

    pk, sk = message_keys(tenant_id, session_id, f"{seq:012d}")
    table.put_item(
        Item={"PK": pk, "SK": sk, "tenant_id": tenant_id, "record_type": "fabric_message"}
    )


def _pref(table, tenant_id, user_id, agent_id):
    from shared_utilities.tenant_keys import user_pk

    table.put_item(
        Item={
            "PK": user_pk(tenant_id, user_id),
            "SK": f"AGENTPREF#{agent_id}",
            "tenant_id": tenant_id,
            "record_type": "fabric_user_agent_pref",
        }
    )


def _registry(table, tenant_id, registry, entity_id):
    from shared_utilities.tenant_keys import registry_keys

    pk, sk = registry_keys(tenant_id, registry, entity_id)
    table.put_item(
        Item={"PK": pk, "SK": sk, "tenant_id": tenant_id, "record_type": f"fabric_{registry}"}
    )


def _seed_tenant(run_repo, session_repo, table, tenant_id):
    _run(run_repo, tenant_id, "run-1")
    _run(run_repo, tenant_id, "run-2")
    _session(session_repo, tenant_id, "sess-1")
    _msg(table, tenant_id, "sess-1", 1)
    _pref(table, tenant_id, "u-1", "a-1")
    _registry(table, tenant_id, "agents", "agent-1#META")


def test_erase_deletes_every_row_of_the_tenant(aws):
    table = aws["agents_table"]
    run_repo = fr.RunRepository(table=table)
    session_repo = fr.SessionRepository(table=table)
    _seed_tenant(run_repo, session_repo, table, "t-1")
    eraser = fr.TenantFabricEraser(run_repository=run_repo, session_repository=session_repo)

    counts = eraser.erase("t-1")

    # Runs gone.
    assert run_repo.get("run-1", tenant_id="t-1") is None
    assert run_repo.get("run-2", tenant_id="t-1") is None
    # Session + message gone.
    assert session_repo.get("t-1", "sess-1") is None
    from shared_utilities.tenant_keys import message_keys, registry_keys, user_pk

    pk, sk = message_keys("t-1", "sess-1", f"{1:012d}")
    assert table.get_item(Key={"PK": pk, "SK": sk}).get("Item") is None
    # Pref gone.
    assert (
        table.get_item(Key={"PK": user_pk("t-1", "u-1"), "SK": "AGENTPREF#a-1"}).get("Item") is None
    )
    # Registry row gone.
    rpk, rsk = registry_keys("t-1", "agents", "agent-1#META")
    assert table.get_item(Key={"PK": rpk, "SK": rsk}).get("Item") is None
    # The ERASED# marker is preserved.
    assert run_repo.erased_marker("t-1") is not None
    assert counts["runs"] == 2


def test_erase_leaves_another_tenant_untouched(aws):
    table = aws["agents_table"]
    run_repo = fr.RunRepository(table=table)
    session_repo = fr.SessionRepository(table=table)
    _seed_tenant(run_repo, session_repo, table, "t-1")
    _seed_tenant(run_repo, session_repo, table, "t-2")

    fr.TenantFabricEraser(run_repository=run_repo, session_repository=session_repo).erase("t-1")

    # t-2 is wholly intact.
    assert run_repo.get("run-1", tenant_id="t-2") is not None
    assert run_repo.get("run-2", tenant_id="t-2") is not None
    assert session_repo.get("t-2", "sess-1") is not None
    from shared_utilities.tenant_keys import registry_keys

    rpk, rsk = registry_keys("t-2", "agents", "agent-1#META")
    assert table.get_item(Key={"PK": rpk, "SK": rsk}).get("Item") is not None
    # And t-2 has no erasure marker.
    assert run_repo.erased_marker("t-2") is None


def test_erase_preserves_the_marker_row(aws):
    table = aws["agents_table"]
    run_repo = fr.RunRepository(table=table)
    session_repo = fr.SessionRepository(table=table)
    _run(run_repo, "t-1", "run-1")
    eraser = fr.TenantFabricEraser(run_repository=run_repo, session_repository=session_repo)
    eraser.erase("t-1")
    # A second erase is idempotent and the marker still stands.
    eraser.erase("t-1")
    raw = table.get_item(Key={"PK": "TENANT#t-1", "SK": "ERASED#agents"}).get("Item")
    assert raw is not None


def test_actors_dedupes_user_agent_pairs(aws):
    table = aws["agents_table"]
    session_repo = fr.SessionRepository(table=table)
    _session(session_repo, "t-1", "s1", user_id="u-1", agent_id="a-1")
    _session(session_repo, "t-1", "s2", user_id="u-1", agent_id="a-1")  # dup actor
    _session(session_repo, "t-1", "s3", user_id="u-1", agent_id="a-2")  # distinct
    _session(session_repo, "t-1", "s4", user_id="u-2", agent_id="a-1")  # distinct
    eraser = fr.TenantFabricEraser(
        run_repository=fr.RunRepository(table=table), session_repository=session_repo
    )
    actors = eraser.actors("t-1")
    pairs = sorted((a["user_id"], a["agent_id"]) for a in actors)
    assert pairs == [("u-1", "a-1"), ("u-1", "a-2"), ("u-2", "a-1")]


def test_session_list_for_tenant_is_tenant_scoped(aws):
    table = aws["agents_table"]
    session_repo = fr.SessionRepository(table=table)
    _session(session_repo, "t-1", "s1")
    _session(session_repo, "t-2", "s2")
    sessions = session_repo.list_for_tenant("t-1")
    assert {s.session_id for s in sessions} == {"s1"}

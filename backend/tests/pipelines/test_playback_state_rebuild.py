"""State-index rebuild tool tests.

Project through the current contract, validate, atomic alias swap, previous
index retained — what the mandatory alias pair exists for.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

TENANT = "tenant-a"
TARGET = "ml-pipeline-execution-state-000002"


def _exec_item(execution_id: str, *, tenant_id: str = TENANT, **extra) -> dict:
    return {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"EXEC#{execution_id}",
        "tenant_id": tenant_id,
        "execution_id": execution_id,
        "pipeline_id": "pipe-1",
        "status": "succeeded",
        "start_time": "2026-08-08T10:00:00+00:00",
        "end_time": "2026-08-08T10:05:00+00:00",
        **extra,
    }


class FakeExecTable:
    """In-memory executions table with the scan/get_item surface the tool uses."""

    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def scan(self, **kwargs):
        # Single-page scan (the tool's pagination is exercised via Limit
        # slicing in the dedicated test).
        start = int(kwargs.get("ExclusiveStartKey", {}).get("offset", 0) or 0)
        limit = int(kwargs.get("Limit", len(self.items)))
        page = self.items[start : start + limit]
        resp: dict = {"Items": page}
        if start + len(page) < len(self.items):
            resp["LastEvaluatedKey"] = {"offset": start + len(page)}
        return resp

    def get_item(self, *, Key):  # noqa: N803 — boto surface
        for item in self.items:
            if item["PK"] == Key["PK"] and item["SK"] == Key["SK"]:
                return {"Item": item}
        return {}


def _rebuild(payload: dict, table, os_client) -> dict:
    from pipelines.workers.playback_state_rebuild.handler import rebuild

    return rebuild(payload, table=table, os_client=os_client)


class TestProjectPhase:
    def test_projects_exec_rows_through_the_current_contract(self):
        table = FakeExecTable([_exec_item("e1"), _exec_item("e2")])
        os_client = MagicMock()

        result = _rebuild({"phase": "project", "target_index": TARGET}, table, os_client)

        assert result["projected"] == 2
        assert result["next_token"] is None
        assert os_client.index.call_count == 2
        kwargs = os_client.index.call_args.kwargs
        assert kwargs["index"] == TARGET
        doc = kwargs["body"]
        # The SAME contract the live dispatcher writes.
        assert doc["status"] == "succeeded"
        assert doc["root_execution_id"] == "e2"
        assert doc["root_resolution_status"] == "resolved"
        # Born unverified — the repair sweep re-verifies after cutover;
        # a rebuild never fakes a reconciler verdict.
        assert doc["playback"] == {"coverage": "none"}

    def test_parent_chain_resolves_and_degrades_honestly(self):
        table = FakeExecTable(
            [
                _exec_item("parent"),
                _exec_item("child", parent_execution_id="parent"),
                _exec_item("orphan", parent_execution_id="ghost"),
            ]
        )
        os_client = MagicMock()

        result = _rebuild({"phase": "project", "target_index": TARGET}, table, os_client)

        docs = {c.kwargs["id"]: c.kwargs["body"] for c in os_client.index.call_args_list}
        assert docs["child"]["root_execution_id"] == "parent"
        assert docs["orphan"]["root_execution_id"] == "orphan"
        assert docs["orphan"]["root_resolution_status"] == "degraded"
        assert result["degraded_roots"] == 1

    def test_rejects_alias_or_foreign_targets(self):
        table = FakeExecTable([])
        with pytest.raises(ValueError, match="concrete"):
            _rebuild(
                {"phase": "project", "target_index": "ml-pipeline-execution-state-write"},
                table,
                MagicMock(),
            )
        with pytest.raises(ValueError, match="target_index"):
            _rebuild({"phase": "project", "target_index": "some-other-index"}, table, MagicMock())


class TestCutoverPhase:
    def _os(self, *, count: int = 10, current: list[str] | None = None) -> MagicMock:
        os_client = MagicMock()
        os_client.count.return_value = {"count": count}
        os_client.indices.get_alias.return_value = dict.fromkeys(
            current or ["ml-pipeline-execution-state-v1"], {}
        )
        return os_client

    def test_swaps_both_aliases_in_one_atomic_call(self):
        os_client = self._os()
        result = _rebuild({"phase": "cutover", "target_index": TARGET}, MagicMock(), os_client)

        os_client.indices.update_aliases.assert_called_once()
        actions = os_client.indices.update_aliases.call_args.kwargs["body"]["actions"]
        removes = [a["remove"] for a in actions if "remove" in a]
        adds = [a["add"] for a in actions if "add" in a]
        # Both aliases move in ONE call — readers and writers together.
        assert {a["alias"] for a in adds} == {
            "ml-pipeline-execution-state-write",
            "ml-pipeline-execution-state-read",
        }
        assert all(a["index"] == TARGET for a in adds)
        assert all(r["index"] == "ml-pipeline-execution-state-v1" for r in removes)
        # The rollback window: the previous index is reported, never deleted.
        assert result["previous_indices"]["ml-pipeline-execution-state-write"] == [
            "ml-pipeline-execution-state-v1"
        ]

    def test_refuses_to_cut_over_to_an_empty_index(self):
        os_client = self._os(count=0)
        with pytest.raises(ValueError, match="zero documents"):
            _rebuild({"phase": "cutover", "target_index": TARGET}, MagicMock(), os_client)
        os_client.indices.update_aliases.assert_not_called()

        # Explicit override for the genuinely-empty case (fresh environment).
        result = _rebuild(
            {"phase": "cutover", "target_index": TARGET, "allow_empty": True},
            MagicMock(),
            os_client,
        )
        assert result["doc_count"] == 0


class TestStatusPhase:
    def test_reports_alias_mapping_and_counts(self):
        os_client = MagicMock()
        os_client.indices.get_alias.return_value = {"ml-pipeline-execution-state-v1": {}}
        os_client.count.return_value = {"count": 42}

        result = _rebuild({"phase": "status"}, MagicMock(), os_client)

        assert result["aliases"]["ml-pipeline-execution-state-write"] == [
            "ml-pipeline-execution-state-v1"
        ]
        assert result["doc_counts"]["ml-pipeline-execution-state-v1"] == 42
        # FGAC regression (found live): an unqualified GET /_alias/{name}
        # resolves across ALL indices and the security plugin 403s it —
        # every get_alias must be scoped to the role-owned state pattern.
        for call in os_client.indices.get_alias.call_args_list:
            assert call.kwargs["index"] == "ml-pipeline-execution-state*"


class TestDispatch:
    def test_unknown_phase_fails_closed(self):
        with pytest.raises(ValueError, match="unknown phase"):
            _rebuild({"phase": "delete-everything"}, MagicMock(), MagicMock())


class KeyedPaginatingExecTable:
    """A fake that resumes on a REAL ``{PK, SK}`` exclusive start key.

    ``FakeExecTable`` above resumes on a synthetic ``{"offset": n}``, so it cannot
    distinguish "resume after the last page" from "resume after the last row I
    actually projected" — which is the whole defect this class exists to catch.
    """

    def __init__(self, items: list[dict], page_size: int = 500) -> None:
        # Sorted the way DynamoDB would return them within a partition.
        self.items = sorted(items, key=lambda i: (i["PK"], i["SK"]))
        self.page_size = page_size
        self.scans: list[dict] = []

    def scan(self, **kwargs):
        self.scans.append(dict(kwargs))
        start = kwargs.get("ExclusiveStartKey")
        rows = self.items
        if start:
            after = (start["PK"], start["SK"])
            rows = [i for i in rows if (i["PK"], i["SK"]) > after]
        limit = int(kwargs.get("Limit", self.page_size))
        page = rows[: min(limit, self.page_size)]
        resp: dict = {"Items": page}
        if len(rows) > len(page):
            last = page[-1]
            resp["LastEvaluatedKey"] = {"PK": last["PK"], "SK": last["SK"]}
        return resp

    def get_item(self, *, Key):  # noqa: N803 — boto surface
        for item in self.items:
            if item["PK"] == Key["PK"] and item["SK"] == Key["SK"]:
                return {"Item": item}
        return {}


class TestProjectSliceBoundaryLosesNothing:
    """Every EXEC row is projected exactly once across bounded slices.

    The tool stops at ``_MAX_ROWS`` and hands back a continuation. It used to hand
    back the scan's ``LastEvaluatedKey``, which points past the whole PAGE — so
    rows in that page that had not been projected yet were skipped forever, while
    the run reported success. A rebuilt index was quietly missing executions.
    """

    def test_every_exec_row_is_projected_exactly_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pipelines.workers.playback_state_rebuild import handler as mod

        # Cap below the page size so the stop lands mid-page.
        monkeypatch.setattr(mod, "_MAX_ROWS", 3)

        items = [_exec_item(f"pipe-abc-{i:04d}") for i in range(8)]
        table = KeyedPaginatingExecTable(items, page_size=500)
        os_client = MagicMock()

        indexed: list[str] = []
        os_client.index.side_effect = lambda **kw: indexed.append(kw["id"])

        token = None
        slices = 0
        while True:
            payload = {"phase": "project", "target_index": TARGET}
            if token:
                payload["next_token"] = token
            result = mod._project_slice(payload, table, os_client)
            slices += 1
            token = result["next_token"]
            assert slices <= 12, "did not terminate"
            if not token:
                break

        expected = [i["execution_id"] for i in items]
        # Pre-fix: the first slice projected 3 rows and returned LastEvaluatedKey
        # for the whole page, so rows 4-8 were never projected.
        assert sorted(indexed) == sorted(expected)
        assert len(indexed) == len(set(indexed)), "a row was projected twice"

    def test_continuation_is_the_last_projected_row_not_the_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pipelines.workers.playback_state_rebuild import handler as mod

        monkeypatch.setattr(mod, "_MAX_ROWS", 2)

        items = [_exec_item(f"pipe-abc-{i:04d}") for i in range(5)]
        table = KeyedPaginatingExecTable(items, page_size=500)
        os_client = MagicMock()

        result = mod._project_slice({"phase": "project", "target_index": TARGET}, table, os_client)

        assert result["projected"] == 2
        # The 2nd row's own key — not a page boundary past all five.
        assert result["next_token"] == {"PK": items[1]["PK"], "SK": items[1]["SK"]}

"""The preview row for a schema a template uninstall retired (schema-reinstall-after-uninstall).

The resolver says ``upgrade`` with ``revive``; the planner turns that into an ordinary
``update`` row, not a reconcile — the retired major governs nothing, so there is nothing to
diff — and refuses it when the block itself is not active, because a tenant who deprecated
or archived the block made a decision the marker does not record.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from templates.domain.installations import InstalledResourceRecord
from templates.domain.resolution import Action, ResourceResolution
from templates.domain.update_plan import Disposition
from templates.infra.destinations import Actor
from templates.infra.installation_planner import InstallationPlanner


class _Destinations:
    def __init__(self, observed):
        self.observed = observed
        self.reads: list[str] = []

    def observe(self, *, destination, runtime_resource_id, actor, variant=None, scope=None):
        self.reads.append(runtime_resource_id)
        return self.observed


def _row(observed):
    planner = InstallationPlanner(
        catalog=None,
        imports=None,
        installations=None,
        artifacts=None,
        destinations=_Destinations(observed),
    )
    planned = SimpleNamespace(
        resource_logical_id="schema.song-structure",
        kind="schema",
        destination="schemas",
        variant="asset/segment",
        source_resource_id="song-section-segment-schema",
        level=0,
        depends_on=(),
    )
    res = ResourceResolution(
        kind="schema",
        resource_ref="song-section-segment-schema",
        resource_key="schema:song-section-segment-schema",
        action=Action.UPGRADE,
        logical_id="schema.song-structure",
        from_version="1.0.0",
        to_version="1.0.0",
        revive=True,
    )
    record = InstalledResourceRecord(
        resource_key="schema:song-section-segment-schema",
        kind="schema",
        resource_ref="song-section-segment-schema",
        destination="schemas",
        runtime_resource_id="blk-1",
        version="1.0.0",
        state="removed",
        removed_reason="uninstalled",
    )
    row = planner._revive_row(
        actor=Actor.for_user("t-1", "u-1"), planned_row=planned, res=res, record=record
    )
    return row, planner.destinations


def test_an_active_block_is_republished_as_an_ordinary_update() -> None:
    row, destinations = _row({"data": {"blockId": "blk-1", "status": "active"}})
    assert row.disposition == Disposition.UPDATE.value
    assert (row.runtime_resource_id, row.from_version, row.to_version) == (
        "blk-1",
        "1.0.0",
        "1.0.0",
    )
    assert row.update_verb != "none"
    assert "uninstall" in row.reason
    assert destinations.reads == ["blk-1"]


@pytest.mark.parametrize("status", ["deprecated", "archived"])
def test_a_block_the_tenant_retired_is_refused(status: str) -> None:
    row, _ = _row({"data": {"blockId": "blk-1", "status": status}})
    assert row.disposition == Disposition.REFUSED.value
    assert status in row.reason


def test_an_unreadable_block_is_refused() -> None:
    row, _ = _row(None)
    assert row.disposition == Disposition.REFUSED.value


def _prompt_row(observed):
    planner = InstallationPlanner(
        catalog=None,
        imports=None,
        installations=None,
        artifacts=None,
        destinations=_Destinations(observed),
    )
    planned = SimpleNamespace(
        resource_logical_id="prompt.extraction",
        kind="prompt",
        destination="prompts",
        variant=None,
        source_resource_id="news-interview-extraction-prompt",
        level=0,
        depends_on=(),
    )
    res = ResourceResolution(
        kind="prompt",
        resource_ref="news-interview-extraction-prompt",
        resource_key="prompt:news-interview-extraction-prompt",
        action=Action.UPGRADE,
        logical_id="prompt.extraction",
        from_version="1.0.0",
        to_version="1.1.0",
        revive=True,
    )
    record = InstalledResourceRecord(
        resource_key="prompt:news-interview-extraction-prompt",
        kind="prompt",
        resource_ref="news-interview-extraction-prompt",
        destination="prompts",
        runtime_resource_id="01PROMPT",
        version="1.0.0",
        state="removed",
        removed_reason="uninstalled",
    )
    return planner._revive_row(
        actor=Actor.for_user("t-1", "u-1"), planned_row=planned, res=res, record=record
    )


@pytest.mark.parametrize("status", ["archived", "active", "draft"])
def test_an_archived_prompt_is_revived_because_the_worker_restores_it_first(status: str) -> None:
    row = _prompt_row({"data": {"promptId": "01PROMPT", "status": status}})
    assert row.disposition == Disposition.UPDATE.value
    assert row.runtime_resource_id == "01PROMPT"


def test_a_schema_block_that_is_archived_is_still_refused() -> None:
    """Only a destination with a revive route expects its own archive; a schema block the
    tenant archived is a decision the marker does not record."""
    row, _ = _row({"data": {"blockId": "blk-1", "status": "archived"}})
    assert row.disposition == Disposition.REFUSED.value

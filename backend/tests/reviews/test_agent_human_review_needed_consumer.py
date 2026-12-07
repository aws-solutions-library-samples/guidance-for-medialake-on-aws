"""Consumer golden test: AgentHumanReviewNeeded through reviews.

Step 10 (tests first). The ``AgentHumanReviewNeeded`` golden fixture
(``contracts/events/fixtures/agent-human-review-needed.valid.json``) is fed
through the reviews consumer's pure mapping function
``_command_from_agent_event`` (backend/src/reviews/workers/reviews_events/handler.py).

The contract (``AgentHumanReviewNeeded`` description) requires that
``title``, ``agent_id``, ``agent_execution_id`` and ``on_behalf_of`` reach the
created review's command — not merely that the event is accepted. The consumer
reads the run id under ``agent_execution_id`` (it never reads ``run_id``), so
the fixture carries both and this test asserts the run id arrives through the
key the consumer reads.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

# The reviews conftest puts backend/src/reviews on sys.path, which is why this
# test lives in the reviews domain: the agents domain has its own bare ``api``
# package and the two cannot share one pytest process.
_BACKEND = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND.parent
_FIXTURE = _REPO_ROOT / "contracts" / "events" / "fixtures" / "agent-human-review-needed.valid.json"


def _load_detail() -> dict:
    assert _FIXTURE.exists(), f"missing golden fixture: {_FIXTURE}"
    with _FIXTURE.open(encoding="utf-8") as handle:
        return json.load(handle)["detail"]


def test_review_needed_fixture_maps_title_agent_id_execution_id_on_behalf_of_R08():
    reviews_events = pytest.importorskip(
        "workers.reviews_events.handler",
        reason="reviews worker bundle not importable in this environment",
    )
    detail = _load_detail()

    cmd = reviews_events._command_from_agent_event(detail)

    assert cmd.title == detail["title"]
    assert cmd.agent_id == detail["agent_id"]
    # The consumer reads the run id under agent_execution_id (never run_id).
    assert cmd.agent_execution_id == detail["agent_execution_id"]
    assert cmd.on_behalf_of == detail["on_behalf_of"]
    # And the asset(s) and type survive the mapping, so a real review is built.
    assert [a.asset_id for a in cmd.assets] == detail["asset_ids"]
    assert cmd.type_id == detail["type_id"]

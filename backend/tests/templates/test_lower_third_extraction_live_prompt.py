"""lower-third-extraction-live-prompt (live-hour-interview-analysis design FU3).

1.0.0 is the shared prompt's text with prompt caching off on every segment. The text is a
copy, and a copy drifts, so the body is compared with the shared prompt's: everything equal
except ``cacheable``. 1.1.0 adds the LISTING kind (schedule and "Later Today" panels are
never a name card) and is compared with 1.0.0: only the system and task text change.
"""

from __future__ import annotations

import pytest
import yaml

from tests.shipped_templates import resource_dir

LIVE = "lower-third-extraction-live-prompt"
SHARED = "lower-third-extraction-prompt"


def _load(resource: str, name: str, version: str = "1.0.0") -> dict:
    return yaml.safe_load((resource_dir(resource, version) / name).read_text())


@pytest.mark.parametrize("version", ["1.0.0", "1.0.0"])
def test_no_segment_is_cacheable(version: str) -> None:
    segments = _load(LIVE, "body.yaml", version)["draft"]["segments"]
    assert segments
    assert all(segment["cacheable"] is False for segment in segments)


def _segment(body: dict, segment_id: str) -> str:
    return next(s for s in body["draft"]["segments"] if s["segmentId"] == segment_id)[
        "templateBody"
    ]


def test_1_1_0_names_a_listing_and_refuses_it_as_a_name_card() -> None:
    role = _segment(_load(LIVE, "body.yaml", "1.0.0"), "role")
    assert "(D) LISTING" in role
    for panel in ("TV Schedule", "Later Today", "Coming Up"):
        assert panel in role
    assert "A name inside a LISTING is never a name card" in role
    task = _segment(_load(LIVE, "body.yaml", "1.0.0"), "task")
    assert "listing panel (kind D)" in task


def test_1_1_0_changes_only_the_reading_rules() -> None:
    old, new = _load(LIVE, "body.yaml"), _load(LIVE, "body.yaml", "1.0.0")
    assert new["draft"]["outputContract"] == old["draft"]["outputContract"]
    assert new["draft"]["slots"] == old["draft"]["slots"]
    assert new["draft"]["invocationContext"] == old["draft"]["invocationContext"]
    for old_seg, new_seg in zip(old["draft"]["segments"], new["draft"]["segments"], strict=True):
        if old_seg["segmentId"] in ("role", "task"):
            assert new_seg["templateBody"].startswith(old_seg["templateBody"].split("\n")[0])
            continue
        assert new_seg == old_seg
    assert (
        _load(LIVE, "manifest.yaml", "1.0.0")["metadata"]["name"] == "Lower Third Extraction (Live)"
    )


def test_the_tenant_prompt_name_differs_from_the_shared_prompt() -> None:
    live = _load(LIVE, "manifest.yaml")["metadata"]
    shared = _load(SHARED, "manifest.yaml")["metadata"]
    assert live["name"] == "Lower Third Extraction (Live)"
    assert live["name"] != shared["name"]
    assert live["kind"] == "prompt"

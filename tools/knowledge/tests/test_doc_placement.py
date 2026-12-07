"""doc_placement: which tracked Markdown may live outside openwiki/."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doc_placement  # noqa: E402


def test_the_aidlc_workflow_record_is_an_allowed_home():
    # The workflow engine writes its record (state, stage artefacts, audit shards)
    # under aidlc/ and reads it back from there: evidence, like results/.
    files = [
        "aidlc/spaces/default/intents/example-intent/aidlc-state.md",
        "aidlc/spaces/default/codekb/repo/architecture.md",
        "aidlc/scopes/example-scope.md",
    ]
    assert doc_placement.violations(files) == []


def test_the_platform_seeder_bundle_ships_its_skills_and_instructions():
    # SKILL.md files and agent instructions are seeded data, read at deploy time.
    bundle = "infra/custom_resources/platform_seeder/bundle/"
    files = [
        bundle + "interface-instructions.md",
        bundle + "skills/asset-discovery/SKILL.md",
        bundle + "skills/asset-discovery/references/search-filters.md",
    ]
    assert doc_placement.violations(files) == []


def test_a_new_prose_tree_still_fails():
    out = doc_placement.violations(["docs/design/new-thing.md", "notes/aidlc/x.md"])
    assert len(out) == 2

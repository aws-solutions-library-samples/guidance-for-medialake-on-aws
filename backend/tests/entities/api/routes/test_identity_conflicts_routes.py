"""Evidence conflicts and the human decisions the assign nodes read (person-faces)."""

from __future__ import annotations

import api.handler  # noqa: F401 — triggers route registration

TENANT = "tenant-1"
OLD, NEW = "a" * 24, "b" * 24


def test_only_decisions_under_the_listed_assignment_ids_are_returned(voice_registry):
    from infra.identity_proposals_repository import IdentityProposalsRepository
    from routes import identity_conflicts

    repo = IdentityProposalsRepository()
    for assignment, person in ((OLD, "person-old"), (NEW, "person-new")):
        repo.put_human_decision(
            TENANT,
            scope="asset-1",
            assignment_id=assignment,
            subject="F1",
            person_id=person,
            decided_by="u-1",
        )
    found = identity_conflicts.decisions(TENANT, "asset-1", [NEW])
    assert [(d.assignment_id, d.subject, d.person_id) for d in found] == [(NEW, "F1", "person-new")]


def test_a_conflict_needs_two_different_persons():
    import pytest
    from pydantic import ValidationError

    from models import IdentityConflictRequest

    with pytest.raises(ValidationError):
        IdentityConflictRequest.model_validate(
            {
                "scopeAssetId": "asset-1",
                "assignmentId": NEW,
                "authorization": {"policyRef": "p", "runId": "r"},
                "subject": "S1",
                "personIds": ["p1", "p1"],
            }
        )

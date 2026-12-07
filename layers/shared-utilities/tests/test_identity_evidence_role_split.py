"""Who may READ identity evidence, and who may WRITE it.

`entities.evidence:*` is a governance surface, so the
three system sets deliberately disagree about it and each disagreement is a decision
rather than an oversight. This file locks the truth table, because the whole thing is
four dict entries that a "harmonize the roles" refactor would flatten without any route
test noticing:

* **Editor holds `entities.evidence:read`.** The Editor already holds
  `entities:transition` and `reviews.identity:decide` — it promotes, verifies and MERGES
  identities. "Are these two the same person?" is not answerable without seeing what
  already identifies each of them (which celebrity id, which voice vector address,
  attached by whom under which authorization), so withholding the read left the role able
  to merge two identities while blind to the evidence that says whether it should.
* **Viewer does NOT.** A Viewer reads the catalogue; evidence is the record of what
  identifies a person, and reading it is a curation/audit act rather than browsing.
* **Neither holds `entities.evidence:attach`.** Binding evidence is a governed write
  whose authorization block (a `reviewId`, or a `policyRef` + run id) only means something
  if the writers are the review path and the pipeline rather than anyone who may edit an
  entity. It stays with the Admin wildcard and `pipeline-node`, exactly like
  `entities.faces:attach`.

The asymmetry between read and attach is the point: this is the first capability the
Editor holds on a `entities.*`-suffixed governance resource, so the read/write split has
to be asserted rather than assumed.

Propagation note: the deploy-time seeder CR hashes `system_permission_sets.py`
(`permissions_service.py` → `definitions_content_hash`), so editing this table re-invokes
the seeder with `force=True` on the next deploy and existing tenants are upserted. There
is no manual version counter to bump — but there is also no propagation at all without a
deploy.
"""

from __future__ import annotations

import pytest
from shared_utilities.system_permission_sets import (
    SYSTEM_EDITOR_ID,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
    build_system_permission_sets,
)

_READ = "entities.evidence:read"
_ATTACH = "entities.evidence:attach"


@pytest.fixture(scope="module")
def sets() -> dict:
    """The default tenant's definitions — where the system sets are authored."""
    built = build_system_permission_sets(is_default=True)
    # Anti-vacuity: a renamed id would make every membership check below trivially pass.
    for ps_id in (SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID, TENANT_ADMINISTRATORS_ID):
        assert ps_id in built, f"{ps_id} is no longer a seeded system set"
    return built


def _perms(sets: dict, ps_id: str) -> dict:
    return sets[ps_id]["permissions"]


class TestTheEditorCanReadEvidence:
    def test_editor_holds_the_read(self, sets):
        assert _perms(sets, SYSTEM_EDITOR_ID).get(_READ) is True, (
            "The Editor must hold entities.evidence:read. It merges identities "
            "(entities:transition) and decides identity reviews "
            "(reviews.identity:decide); without the read it can merge two people while "
            "unable to see the evidence that says whether they are the same."
        )

    def test_the_editor_still_holds_the_capabilities_that_make_the_read_necessary(self, sets):
        """If either of these ever leaves the Editor, revisit the read: the argument for
        granting it is that this role makes identity JUDGEMENTS."""
        editor = _perms(sets, SYSTEM_EDITOR_ID)
        assert editor.get("entities:transition") is True
        assert editor.get("reviews.identity:decide") is True


class TestTheViewerCannot:
    def test_viewer_does_not_hold_the_read(self, sets):
        assert _READ not in _perms(sets, SYSTEM_VIEWER_ID), (
            "The Viewer must NOT hold entities.evidence:read. Reading what identifies a "
            "person is a curation/audit act, not browsing. Do not add it to harmonize "
            "the sets with the Editor."
        )

    def test_viewer_keeps_ordinary_entity_reads(self, sets):
        """The denial is scoped to EVIDENCE — a Viewer still browses entities, and a
        regression that took those away would be a different (louder) bug."""
        viewer = _perms(sets, SYSTEM_VIEWER_ID)
        assert viewer.get("entities:read") is True
        assert viewer.get("entities:list") is True


class TestNobodyButAdminWrites:
    @pytest.mark.parametrize("ps_id", [SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID])
    def test_no_role_set_holds_the_attach(self, sets, ps_id):
        assert _ATTACH not in _perms(sets, ps_id), (
            f"{ps_id} must not hold entities.evidence:attach. Binding evidence is a "
            "governed write whose authorization block only means something if the writers "
            "are the review path and the pipeline. It stays with the Admin wildcard and "
            "pipeline-node, exactly like entities.faces:attach."
        )

    @pytest.mark.parametrize("ps_id", [SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID])
    def test_no_role_set_holds_the_face_attach_either(self, sets, ps_id):
        """The precedent this split follows — asserted so the two stay consistent."""
        assert "entities.faces:attach" not in _perms(sets, ps_id)

    def test_the_admin_wildcard_still_covers_both(self, sets):
        admin = _perms(sets, TENANT_ADMINISTRATORS_ID)
        assert admin.get("*:*") is True, (
            "Admin no longer holds the tenant wildcard, so it may no longer cover "
            "entities.evidence:attach — grant it explicitly or revisit this split."
        )

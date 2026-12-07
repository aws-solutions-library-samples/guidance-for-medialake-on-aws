"""Who may read the Models Service, and who may invoke or administer it.

Found by post-deploy validation on a test deployment: an Editor could keep a
generated result as an asset (``POST /models/jobs/*/save`` gates on
``assets:create``) but got 403 reading the very job it was saving, because the
Editor set held no ``models:*`` scope at all.

The truth table this file locks:

* **Editor holds ``models:read``** — job, catalog, selectable and usage reads.
* **Editor does NOT hold ``models:invoke`` or any models write.** Running a model
  spends money on an external provider and stays an Admin decision; provider,
  alias and policy management stay with the Admin wildcard.
* **Viewer holds no ``models:*`` scope.** The UI hides the AI Models entry for it.

Propagation: editing ``system_permission_sets.py`` changes the seeder's content
hash, so the next deploy re-seeds existing tenants.
"""

from __future__ import annotations

import pytest
from shared_utilities.system_permission_sets import (
    SYSTEM_EDITOR_ID,
    SYSTEM_VIEWER_ID,
    build_system_permission_sets,
)


@pytest.fixture(scope="module", params=[True, False], ids=["default-tenant", "other-tenant"])
def sets(request) -> dict:
    built = build_system_permission_sets(is_default=request.param)
    for ps_id in (SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID):
        assert ps_id in built, f"{ps_id} is no longer a seeded system set"
    return built


def _models_scopes(sets: dict, ps_id: str) -> set[str]:
    return {k for k, v in sets[ps_id]["permissions"].items() if v and k.split(":")[0] == "models"}


def test_editor_can_read_models(sets):
    assert _models_scopes(sets, SYSTEM_EDITOR_ID) == {"models:read"}


def test_editor_can_still_save_job_output(sets):
    # The save route gates on assets:create; the read above exists so the Editor can
    # see the job it is saving. If this leaves the Editor, revisit models:read.
    assert sets[SYSTEM_EDITOR_ID]["permissions"].get("assets:create") is True


def test_viewer_holds_no_models_scope(sets):
    assert _models_scopes(sets, SYSTEM_VIEWER_ID) == set()

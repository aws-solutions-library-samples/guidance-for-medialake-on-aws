"""Who may upload, and what the upload dialog needs to let them.

Found by post-deploy validation on a test deployment: an Editor held
``uploads:create`` (presigning succeeded) but got 403 on ``GET /uploads/targets``
(``uploads:list``) and ``GET /uploads/locations`` (``uploads:read``). The dialog then
showed an Upload button over "No upload destinations available", so the managed
intake connector — documented as open to editors and admins — was unusable for them.

The truth table this file locks:

* **Editor holds ``uploads:create``, ``uploads:list`` and ``uploads:read``.** List and
  read are fenced to the caller's own sessions and to targets they may upload to.
* **Editor does NOT manage upload aliases or their grants** (``uploads.aliases:*``).
* **Viewer holds no ``uploads:*`` scope.** It sees no Upload button.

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


def _upload_scopes(sets: dict, ps_id: str) -> set[str]:
    permissions = sets[ps_id]["permissions"]
    return {k for k, v in permissions.items() if v and k.split(":")[0].split(".")[0] == "uploads"}


def test_editor_can_open_the_upload_dialog_and_upload(sets):
    expected = {"uploads:create", "uploads:list", "uploads:read"}
    assert _upload_scopes(sets, SYSTEM_EDITOR_ID) == expected


def test_viewer_cannot_upload(sets):
    assert _upload_scopes(sets, SYSTEM_VIEWER_ID) == set()

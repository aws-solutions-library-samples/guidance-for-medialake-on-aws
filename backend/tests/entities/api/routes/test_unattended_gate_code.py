"""The unattended-identities gate answers 403 with its own code.

``set-entity-state`` (and any other node) must tell this refusal from every other
403, so the gate carries ``UNATTENDED_IDENTITIES_OFF``. The message is unchanged
and the gate is not loosened: review-authorized transitions still pass.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 - triggers route registration
import pytest

from tests.entities.api.routes.test_identity_routes import (  # noqa: F401
    _call,
    _entity,
    _env,
    _event,
    _policy_auth,
)


def _svc_ctx():
    return MagicMock(tenant_id="tenant-1", user_id="svc", principal_type="service", is_service=True)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/entities/e-1/promote", {"identityKind": "human_person"}),
        ("/entities/e-1/verify", {"verificationState": "machine_named"}),
        ("/entities/e-1/archive", {}),
    ],
)
@patch("routes.identity_transitions._repository")
@patch("routes.identity_transitions.get_current_context")
def test_policy_authorized_transition_with_flag_off_carries_the_code(
    mock_ctx, mock_repo, path, body
):
    mock_ctx.return_value = _svc_ctx()
    mock_repo.get.return_value = _entity(identity_kind="unknown_recurring_identity")

    status, response = _call(_event("POST", path, body={**body, **_policy_auth()}))

    assert status == 403
    text = json.dumps(response)
    assert "UNATTENDED_IDENTITIES_OFF" in text
    assert "faces.unattended_identities=false" in text
    assert "requires a reviewId" in text
    mock_repo.update.assert_not_called()

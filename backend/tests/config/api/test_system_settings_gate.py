"""PATCH /config/system writes the default every new tenant inherits.

It used to be gated on ``ctx.is_admin``, which any tenant's admin (``*:*``)
satisfies, so one tenant's admin could change every future tenant's features.
Only a platform-plane scope (the platform-operators set) passes now.
"""

from unittest.mock import patch

import pytest

from shared_utilities.exceptions import ForbiddenError
from shared_utilities.request_context import RequestContext


def _gate(permissions):
    from routes import system_settings

    ctx = RequestContext(tenant_id="t-1", user_id="u-1", permissions=permissions)
    with patch.object(system_settings, "get_current_context", return_value=ctx):
        return system_settings._require_platform_admin()


def test_platform_operator_passes():
    assert _gate(["platform.*:*"]).user_id == "u-1"


def test_specific_platform_scope_passes():
    assert _gate(["platform.config:update"]).user_id == "u-1"


@pytest.mark.parametrize("permissions", [["*:*"], ["config:update"], ["config:*"], []])
def test_tenant_scopes_are_refused(permissions):
    with pytest.raises(ForbiddenError):
        _gate(permissions)

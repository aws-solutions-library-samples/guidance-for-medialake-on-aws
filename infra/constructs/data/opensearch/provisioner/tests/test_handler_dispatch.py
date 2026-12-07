"""Provider-framework dispatch contract for the provisioner entry point.

The onEvent handler RETURNS on success and RAISES on failure — the CDK
Provider framework owns the CloudFormation response. The previous crhelper
wiring swallowed exceptions, so a failed provisioning run (found live: an
invalid events index template) left the stack green with no aliases, no ISM
policy, and no FGAC mappings. These tests pin the fail-loud contract.
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest

# The handler imports requests_aws4auth (a Lambda-layer dependency) at
# module level; it is not part of the infra dev environment, and the
# dispatch contract under test never touches it. opensearchpy and boto3
# ARE present — stubbing them would poison the sibling test modules.
sys.modules.setdefault("requests_aws4auth", MagicMock())

import handler as handler_module  # noqa: E402


def _event(request_type: str) -> dict:
    return {"RequestType": request_type, "ResourceProperties": {}}


class TestHandlerDispatch:
    def test_create_returns_the_physical_resource_id(self):
        with patch.object(handler_module, "create_or_update", return_value="pid-1") as cu:
            result = handler_module.handler(_event("Create"), MagicMock())
        cu.assert_called_once()
        assert result == {"PhysicalResourceId": "pid-1"}

    def test_update_dispatches_to_create_or_update(self):
        with patch.object(handler_module, "create_or_update", return_value="pid-1") as cu:
            handler_module.handler(_event("Update"), MagicMock())
        cu.assert_called_once()

    def test_failure_RAISES_so_the_deploy_fails(self):
        """The load-bearing assertion: a provisioning failure must propagate
        to the framework (CloudFormation FAILED), never be swallowed."""
        with (
            patch.object(
                handler_module, "create_or_update", side_effect=RuntimeError("template invalid")
            ),
            pytest.raises(RuntimeError, match="template invalid"),
        ):
            handler_module.handler(_event("Create"), MagicMock())

    def test_delete_is_a_retaining_noop(self):
        with patch.object(handler_module, "create_or_update") as cu:
            result = handler_module.handler(_event("Delete"), MagicMock())
        cu.assert_not_called()
        assert result["PhysicalResourceId"]

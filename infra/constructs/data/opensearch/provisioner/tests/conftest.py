"""Test bootstrap for the provisioner package.

The runtime modules use flat sibling imports (``from diffing import ...``)
because Lambda unpacks them at ``/var/task`` with no package nesting. Tests
import them through the ``constructs.data.opensearch.provisioner`` package
path, so the provisioner directory itself must be importable for those flat
imports to resolve.
"""

import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

_PROVISIONER_DIR = str(Path(__file__).resolve().parent.parent)
if _PROVISIONER_DIR not in sys.path:
    sys.path.insert(0, _PROVISIONER_DIR)

# ``handler`` imports requests_aws4auth (a Lambda-layer dependency) at module level.
# It is not in the infra dev environment and no test here touches it. opensearchpy
# and boto3 ARE present, and stubbing them would poison sibling modules.
# This suite runs in its own pytest process (see the Makefile ``test-infra`` target),
# so these flat names and the stub cannot leak into the stack tests.
if "requests_aws4auth" not in sys.modules:
    _aws4auth = ModuleType("requests_aws4auth")
    _aws4auth.AWS4Auth = MagicMock
    sys.modules["requests_aws4auth"] = _aws4auth

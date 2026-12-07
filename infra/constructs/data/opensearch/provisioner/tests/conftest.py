"""Test bootstrap for the provisioner package.

The runtime modules use flat sibling imports (``from diffing import ...``)
because Lambda unpacks them at ``/var/task`` with no package nesting. Tests
import them through the ``constructs.data.opensearch.provisioner`` package
path, so the provisioner directory itself must be importable for those flat
imports to resolve.
"""

import sys
from pathlib import Path

_PROVISIONER_DIR = str(Path(__file__).resolve().parent.parent)
if _PROVISIONER_DIR not in sys.path:
    sys.path.insert(0, _PROVISIONER_DIR)

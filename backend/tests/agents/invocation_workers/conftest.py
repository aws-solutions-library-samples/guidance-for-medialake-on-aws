"""Path harness for the Agents worker tests.

The workers import their schema as ``from infra.cold_mappings import ...``, which is
correct at runtime: a Lambda bundle for this domain has ``src/agents`` as its root. So
the tests have to put that same directory on ``sys.path`` or the import resolves to
nothing.

Deliberately does NOT add ``src/agents/api`` the way ``tests/agents/unit/conftest.py``
does. That directory contains a module called ``handler``, and every worker package
contains one too — putting the API directory on the path makes ``import handler``
ambiguous and silently gives whichever won the race. The worker tests import their
handlers by package path (``agents.workers.<worker>.handler``), which is unambiguous
and needs no such entry.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3]

# src/agents — so `infra.cold_mappings` resolves the way it does in the bundle.
_AGENTS_ROOT = _BACKEND / "src" / "agents"
if str(_AGENTS_ROOT) not in sys.path:
    sys.path.insert(0, str(_AGENTS_ROOT))

# src/agents/workers - the bundle root the invocation workers are packaged from, because
# the indexer needs the projector's record mapping and a per-worker bundle cannot see a
# sibling. Their imports are package-qualified against this root.
_WORKERS = _AGENTS_ROOT / "workers"
if str(_WORKERS) not in sys.path:
    sys.path.insert(0, str(_WORKERS))

# The shared-utilities layer, which is a Lambda layer at runtime rather than a
# dependency, so nothing else puts it on the path.
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "1")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "agents")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

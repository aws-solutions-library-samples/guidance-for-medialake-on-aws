"""Conftest for nodes API tests.

Sets up the import environment so that nodes API route modules can be
imported in tests. The route modules use absolute imports (from api.handler)
that assume the Lambda deployment context where nodes/ is the code root.
"""

import os
import sys

# Set required env vars before any route module imports
os.environ.setdefault("NODES_TABLE_NAME", "test-nodes-table")
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://localhost:9200")
os.environ.setdefault("EVENT_BUS_NAME", "test-bus")
os.environ.setdefault("ENVIRONMENT", "dev")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "nodes")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "nodes")

# Add the nodes domain root to sys.path for absolute imports
# (e.g., `from api.handler import app` resolves to nodes/api/handler.py)
_NODES_ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "..", "src", "nodes")
_NODES_ROOT = os.path.normpath(_NODES_ROOT)
if _NODES_ROOT not in sys.path:
    sys.path.insert(0, _NODES_ROOT)

# Also add the api/ subdirectory so route modules can resolve their
# sibling bare imports (``from app import app, tracer`` and
# ``from models import ...``) the same way they do at Lambda runtime.
_NODES_API = os.path.join(_NODES_ROOT, "api")
if _NODES_API not in sys.path:
    sys.path.insert(0, _NODES_API)

# Explicitly import all nodes subpackages so they're in sys.modules.
# Importing the route submodules here forces their module-level
# ``from app import app`` lines to execute (which also registers the
# route functions on the shared ``app`` instance).
import nodes.api  # noqa: E402
import nodes.api.models  # noqa: E402
import nodes.api.routes  # noqa: E402
import nodes.api.routes.blocks  # noqa: E402
import nodes.api.routes.check_updates  # noqa: E402
import nodes.api.routes.create_node  # noqa: E402
import nodes.api.routes.create_node_version  # noqa: E402
import nodes.api.routes.delete_node  # noqa: E402
import nodes.api.routes.get_node  # noqa: E402
import nodes.api.routes.get_node_version  # noqa: E402
import nodes.api.routes.list_node_versions  # noqa: E402
import nodes.api.routes.list_nodes  # noqa: E402
import nodes.api.routes.presets  # noqa: E402
import nodes.api.routes.update_availability  # noqa: E402
import nodes.api.routes.update_node  # noqa: E402
import nodes.api.routes.validate_node_config  # noqa: E402
import nodes.domain  # noqa: E402
import nodes.domain.blocks  # noqa: E402
import nodes.domain.events  # noqa: E402
import nodes.domain.models  # noqa: E402
import nodes.domain.update_availability  # noqa: E402
import nodes.domain.validation  # noqa: E402
import nodes.infra  # noqa: E402
import nodes.infra.block_repository  # noqa: E402
import nodes.infra.repositories  # noqa: E402
import nodes.infra.search_gateway  # noqa: E402, F401

# Register the nodes.* modules under their short names so that
# `from api.models import ...` finds the same module as `from nodes.api.models import ...`
for _name in list(sys.modules):
    if _name.startswith("nodes.") and _name.count(".") >= 1:
        _short = _name[len("nodes.") :]
        if _short not in sys.modules:
            sys.modules[_short] = sys.modules[_name]

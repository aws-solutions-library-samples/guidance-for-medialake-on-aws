"""Property-based tests for Event Routing Completeness.

Event Routing Completeness — For any event type in
GRAPH_SYNC_EVENT_TYPES, the worker routes to a handler (no unhandled events).
Additionally, the handler function referenced in the mapping must exist as a
callable in the handler module.

"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

from hypothesis import given, settings
from hypothesis import strategies as st
from workers.graph_sync.handler import (
    EVENT_HANDLER_MAP,
    GRAPH_SYNC_EVENT_TYPES,
)
from workers.graph_sync.mapper import (
    EVENT_TYPE_TO_HANDLER,
)
from workers.graph_sync.mapper import (
    GRAPH_SYNC_EVENT_TYPES as MAPPER_EVENT_TYPES,
)


def _get_handler_module() -> ModuleType:
    """Return the handler module for introspection."""
    module_name = "workers.graph_sync.handler"
    if module_name in sys.modules:
        return sys.modules[module_name]
    return importlib.import_module(module_name)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestEventRoutingCompleteness:
    """Event Routing Completeness.

    For any event type in GRAPH_SYNC_EVENT_TYPES, the worker routes to a
    handler (no unhandled events).

    """

    @settings(max_examples=50, deadline=None)
    @given(event_type=st.sampled_from(GRAPH_SYNC_EVENT_TYPES))
    def test_every_event_type_has_handler_mapping(self, event_type: str):
        """

        For any event type drawn from GRAPH_SYNC_EVENT_TYPES, there must
        exist a corresponding entry in EVENT_HANDLER_MAP.
        """
        assert event_type in EVENT_HANDLER_MAP, (
            f"Event type '{event_type}' is in GRAPH_SYNC_EVENT_TYPES but has "
            f"no entry in EVENT_HANDLER_MAP — it would be unhandled at runtime."
        )

    @settings(max_examples=50, deadline=None)
    @given(event_type=st.sampled_from(GRAPH_SYNC_EVENT_TYPES))
    def test_every_handler_mapping_resolves_to_callable(self, event_type: str):
        """

        For any event type in GRAPH_SYNC_EVENT_TYPES, the handler name
        referenced in EVENT_HANDLER_MAP must resolve to a callable function
        in the handler module (not just a string mapping to nothing).
        """
        handler_name = EVENT_HANDLER_MAP[event_type]
        handler_module = _get_handler_module()
        handler_fn = getattr(handler_module, handler_name, None)

        assert handler_fn is not None, (
            f"EVENT_HANDLER_MAP maps '{event_type}' → '{handler_name}', "
            f"but '{handler_name}' does not exist in the handler module."
        )
        assert callable(handler_fn), (
            f"EVENT_HANDLER_MAP maps '{event_type}' → '{handler_name}', "
            f"but '{handler_name}' is not callable (type: {type(handler_fn)})."
        )

    @settings(max_examples=50, deadline=None)
    @given(event_type=st.sampled_from(MAPPER_EVENT_TYPES))
    def test_mapper_event_types_consistent_with_handler(self, event_type: str):
        """

        For any event type in the mapper's GRAPH_SYNC_EVENT_TYPES, there
        must be a corresponding entry in EVENT_TYPE_TO_HANDLER, and that
        entry must match the handler module's EVENT_HANDLER_MAP.
        """
        # Mapper has a mapping for this event type
        assert event_type in EVENT_TYPE_TO_HANDLER, (
            f"Mapper GRAPH_SYNC_EVENT_TYPES contains '{event_type}' but "
            f"EVENT_TYPE_TO_HANDLER does not have a mapping for it."
        )

        # Handler module also has a mapping for this event type
        assert event_type in EVENT_HANDLER_MAP, (
            f"Mapper has '{event_type}' but handler EVENT_HANDLER_MAP does not."
        )

        # Both mappings point to the same handler name
        mapper_handler = EVENT_TYPE_TO_HANDLER[event_type]
        handler_handler = EVENT_HANDLER_MAP[event_type]
        assert mapper_handler == handler_handler, (
            f"Inconsistent handler mapping for '{event_type}': "
            f"mapper says '{mapper_handler}', handler says '{handler_handler}'."
        )

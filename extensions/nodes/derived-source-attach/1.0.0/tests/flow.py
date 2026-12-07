"""Run the Default TAMS Pipeline's nodes in one process, for the flow tests.

Each node's handler is a module called ``handler`` in its own Lambda, so the sibling
nodes are loaded from their files under distinct module names.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from node_middleware import NodeContext, NodeInput

_NODES = Path(__file__).resolve().parents[3]


def load(node_id: str, version: str = "1.0.0") -> ModuleType:
    name = f"flow_{node_id.replace('-', '_')}"
    if name in sys.modules:
        return sys.modules[name]
    path = _NODES / node_id / version / "src" / "handler.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def run_node(
    module: ModuleType,
    world: Any,
    *,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One node's output: ``params`` (a trigger's event params) or ``data`` (upstream)."""
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id=module.__name__,
        instance_id=module.__name__,
        version="1.0.0",
        http=world.platform,
        config=config or {},
        logger=logging.getLogger(module.__name__),
    )
    if data is None:
        data = {
            "params": {
                "connector_id": world.connector_id,
                "source_ref": world.source_ref,
                "asset_id": world.source_asset_id,
                "report_interval": 60,
                **(params or {}),
            }
        }
    return module.handler.__wrapped__(ctx, NodeInput(data=data)).data

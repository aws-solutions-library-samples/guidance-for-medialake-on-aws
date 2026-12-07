#!/usr/bin/env python3
"""Write the gateway interceptor's tool annotations from the medialake-api gateway spec.

The interceptor stamps MCP annotations (readOnly, destructive, idempotent, profile) and
titles onto tools/list. They used to ride in a Lambda environment variable, which Lambda
caps at 4 KB for all variables together; 52 tools overflowed it and the AgentsService
deploy failed. They now ship as a file beside the interceptor's code. Run after editing
the spec; ``--check`` fails when the file is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "extensions/agents/interface-agent/gateway/medialake-openapi.json"
OUT = ROOT / "backend/src/agents/workers/gateway_interceptor/tool_annotations.json"
_FLAGS = (
    ("r", "readOnly"),
    ("d", "destructive"),
    ("i", "idempotent"),
    ("p", "profile"),
)


def annotations(spec: dict) -> dict[str, str]:
    """``{operationId: "<flags>|<summary>"}`` for every classified operation."""
    out: dict[str, str] = {}
    for ops in spec["paths"].values():
        for op in ops.values():
            if (
                isinstance(op, dict)
                and "operationId" in op
                and "x-medialake-tool" in op
            ):
                meta = op["x-medialake-tool"]
                flags = "".join(f for f, k in _FLAGS if meta.get(k))
                out[op["operationId"]] = f"{flags}|{op.get('summary') or ''}"
    return dict(sorted(out.items()))


def render() -> str:
    return (
        json.dumps(
            annotations(json.loads(SPEC.read_text("utf-8"))),
            indent=1,
            ensure_ascii=False,
        )
        + "\n"
    )


if __name__ == "__main__":
    text = render()
    if "--check" in sys.argv:
        if not OUT.is_file() or OUT.read_text("utf-8") != text:
            sys.exit(
                f"{OUT.relative_to(ROOT)} is stale: run scripts/gen-tool-annotations.py"
            )
        sys.exit(0)
    OUT.write_text(text, "utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(json.loads(text))} tools)")

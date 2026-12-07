#!/usr/bin/env python3
"""Keep the enforceable facts in `openwiki/contracts/<event>.md` equal to `contracts/events/*.schema.json`.

Rewrites only these bullet lines (never the rest of the file):

    - **detail-type const:** ...
    - **source const:** ...
    - **Required envelope fields:** ...
    - **Required detail fields (N):** ...
    - **Optional declared detail fields (N):** ...

The values are derived exactly as `gen_event_contracts.js` derives them, so a doc written by that
generator and then hand-enriched stays enriched.

Usage:
    refresh_contract_facts.py            # patch in place
    refresh_contract_facts.py --check    # exit 1 if any doc disagrees with its schema (CI)
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
SCHEMAS = REPO / "contracts/events"
DOCS = REPO / "openwiki/contracts"


def _const(schema: dict, prop: str) -> str | None:
    """Only a ``const`` constrains to one value; an ``enum`` is not a const (matches the generator)."""
    node = (schema.get("properties") or {}).get(prop) or {}
    return node.get("const")


def facts(schema: dict) -> dict[str, str]:
    detail = (schema.get("properties") or {}).get("detail") or {}
    top_req = schema.get("required") or []
    det_req = detail.get("required") or []
    optional = [k for k in (detail.get("properties") or {}) if k not in det_req]  # schema order, as the generator
    tick = lambda xs: ", ".join(f"`{x}`" for x in xs) or "none"  # noqa: E731
    return {
        "detail-type const": f"`{_const(schema, 'detail-type') or 'not constrained'}`",
        "source const": f"`{_const(schema, 'source') or 'not constrained'}`",
        "Required envelope fields": tick(top_req),
        "Required detail fields": (len(det_req), tick(det_req)),
        "Optional declared detail fields": (len(optional), tick(optional)),
    }


def patch(text: str, f: dict) -> str:
    for key, val in f.items():
        if isinstance(val, tuple):
            n, v = val
            text = re.sub(
                rf"^- \*\*{re.escape(key)} \(\d+\):\*\* .*$",
                lambda _m, n=n, v=v, key=key: f"- **{key} ({n}):** {v}",
                text, count=1, flags=re.M,
            )
        else:
            text = re.sub(
                rf"^- \*\*{re.escape(key)}:\*\* .*$",
                lambda _m, v=val, key=key: f"- **{key}:** {v}",
                text, count=1, flags=re.M,
            )
    return text


def main() -> int:
    check = "--check" in sys.argv
    stale = []
    for schema_path in sorted(SCHEMAS.glob("*.schema.json")):
        stem = schema_path.name[: -len(".schema.json")]
        doc = DOCS / f"{stem}.md"
        if not doc.exists():
            continue
        text = doc.read_text()
        new = patch(text, facts(json.loads(schema_path.read_text())))
        if new != text:
            stale.append(stem)
            if not check:
                doc.write_text(new)
    if check:
        if stale:
            print(f"STALE contract facts: {', '.join(stale)}")
            print("Run: uv run --python 3.13 python tools/knowledge/refresh_contract_facts.py")
            return 1
        print("Contract facts current for all event contract docs.")
        return 0
    print(f"Refreshed contract facts: {', '.join(stale) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

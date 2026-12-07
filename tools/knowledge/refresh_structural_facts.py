#!/usr/bin/env python3
"""Refresh the code-derived structural facts of every domain.

The facts live in ``domains/<d>/architecture.md`` for a domain in the standard layout and in
``domains/<d>/concept.md`` otherwise (see ``domain_pages.py``).

Owns exactly two regions per concept and nothing else:

1. ``provenance.extracted`` in the frontmatter (route/event/worker/table counts);
2. the body block between ``<!-- generated:facts:begin -->`` / ``<!-- generated:facts:end -->``
   (HTTP route list, event classes, consumed events, CDK detail types, worker dirs,
   domain modules, stack tables, shared_utilities imports).

On the first run against a concept that predates the markers, the legacy generated headings
(``## HTTP API`` … ``## shared_utilities imports (AST)``) are located and wrapped in markers.
Hand-curated sections (deep dives, reviews, "Changes since …") are never touched.

Facts come from ``build_domain_evidence.py`` (AST over decorators/imports/classes, CDK stack
scan) — the same evidence the original generator used — so this is a refresh, not a rewrite.

Usage:
    refresh_structural_facts.py            # rewrite in place
    refresh_structural_facts.py --check    # exit 1 if any concept is stale (CI)
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from domain_pages import domain_pages  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]
OKF = REPO / "openwiki"
BEGIN = "<!-- generated:facts:begin -->"
END = "<!-- generated:facts:end -->"
LEGACY_HEADINGS = (
    "## HTTP API",
    "## Events",
    "## Consumed events (registry)",
    "## CDK EventBridge detail-type patterns",
    "## Worker directories with handler.py",
    "## Python domain modules",
    "## DynamoDB tables (declared in service stack)",
    "## shared_utilities imports (AST)",
)


def _evidence() -> dict:
    subprocess.run(
        [sys.executable, str(REPO / "tools/knowledge/build_domain_evidence.py")],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(pathlib.Path("/tmp/domain_evidence.json").read_text())


def _consumers() -> dict[str, list[str]]:
    path = REPO / "contracts/consumers.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    out: dict[str, set[str]] = {}
    # Registry shape: {"consumers": [{"path": "backend/src/<domain>/...", "consumes": {"events": [...]}}]}
    for c in data.get("consumers") or []:
        m = re.search(r"backend/src/([^/]+)", str(c.get("path") or ""))
        if not m:
            continue
        for e in (c.get("consumes") or {}).get("events") or []:
            out.setdefault(m.group(1), set()).add(str(e))
    # Insertion-ordered like the original generator (JS Set) would be unstable; sort for determinism.
    return {k: sorted(v) for k, v in out.items()}


def _tick(items) -> str:
    return ", ".join(f"`{i}`" for i in items)


def _classify(x: dict):
    direct = sorted(k for k in (x.get("published_event_classes") or {}) if not k.startswith("(var"))
    classes = [k for k in direct if re.match(r"^[A-Z]", k)]
    factories = [k for k in direct if re.match(r"^[a-z_]", k)]
    via_var = any(k.startswith("(var") for k in (x.get("published_event_classes") or {}))
    return classes, factories, via_var


def render_facts(d: str, x: dict, consumers: list[str]) -> str:
    if d == "models":
        return (
            "> `models` is mostly TypeScript: its HTTP routes are in `api/router.ts`. The "
            "self-hosted runtime-model control plane is Python under `runtime/`, with its own "
            "`@app` routes (`runtime/api/routes/`, mounted at `/models/runtime`). Both route sets "
            "are in the generated API tables below.\n"
        )
    classes, factories, via_var = _classify(x)
    mech = x.get("emission_mechanisms") or []
    indirect = via_var or any(
        m in ("injected_publisher", "custom_event_publisher", "boto3_put_events", "event_factory",
              "private_publish_helper")
        for m in mech
    )
    y: list[str] = []
    routes = x.get("routes") or []
    if routes:
        y += [f"## HTTP API ({len(routes)} routes, verified from decorators)", ""]
        by: dict[str, list[str]] = {}
        for verb, p in routes:
            by.setdefault(verb, []).append(p)
        for verb in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            if by.get(verb):
                y.append(f"- **{verb}** ({len(by[verb])}): " + _tick(sorted(by[verb])))
        y.append("")
    else:
        y += ["## HTTP API", "", "No `@app.<verb>()` routes found in this package.", ""]
    y += ["## Events", ""]
    defined = x.get("defined_event_classes") or []
    y.append(
        f"Defined in `domain/events.py` ({len(defined)}): {_tick(defined)}."
        if defined else "No `domain/events.py` class definitions in this package."
    )
    y.append("")
    y.append(
        f"Confirmed emitted via direct `publish_event(Class(...))` ({len(classes)}): {_tick(classes)}."
        if classes else "No direct `publish_event(Class(...))` call was found."
    )
    y.append("")
    if factories:
        y += ["Also emitted via factory/helper call(s): " + ", ".join(f"`{f}()`" for f in factories) + ".", ""]
    if indirect:
        extra = [m for m in mech if m != "direct_publish_event_class"] + (["publish_event(variable)"] if via_var else [])
        y += [f"> Emission also uses indirection ({', '.join(extra)}), so the confirmed-direct list is a "
              "**lower bound**; the full emitted set was not exhaustively traced.", ""]
    if consumers:
        y += ["## Consumed events (registry)", "",
              f"`contracts/consumers.json` registers this domain as consuming: {_tick(consumers)}. "
              "Corroborate with the domain CDK rule before treating as live.", ""]
    if x.get("cdk_detail_type_patterns"):
        y += ["## CDK EventBridge detail-type patterns", "", _tick(x["cdk_detail_type_patterns"]), "",
              "Literal/symbolic patterns from the service stack; symbolic constants are not rewritten "
              "as guessed wire values.", ""]
    if x.get("workers"):
        y += [f"## Worker directories with handler.py ({len(x['workers'])})", "", _tick(x["workers"]), "",
              "Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK "
              "event source.", ""]
    if x.get("domain_modules"):
        y += [f"## Python domain modules ({len(x['domain_modules'])})", "", _tick(x["domain_modules"]), ""]
    if x.get("stack_tables"):
        y += ["## DynamoDB tables (declared in service stack)", "", _tick(x["stack_tables"]), ""]
    if x.get("shared_utilities_imports"):
        y += ["## shared_utilities imports (AST)", "", _tick(x["shared_utilities_imports"]), ""]
    return "\n".join(y).rstrip() + "\n"


def render_extracted(d: str, x: dict) -> list[str]:
    classes, _, via_var = _classify(x)
    mech = x.get("emission_mechanisms") or []

    def q(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    lines = [
        q(f"{len(x.get('routes') or [])} HTTP route(s) parsed from @app.<verb>() decorators (verb+path)."),
        q(f"{len(x.get('defined_event_classes') or [])} event class(es) defined in domain/events.py; "
          f"{len(classes)} class(es) confirmed emitted via a direct publish_event(Class(...)) call."),
        q("Emission mechanisms detected: "
          + (", ".join(mech) if mech else "none detected via known patterns")
          + (", publish_event(variable)" if via_var else "") + "."),
    ]
    if x.get("cdk_detail_type_patterns"):
        lines.append(q("CDK detail_type patterns in the service stack: " + ", ".join(x["cdk_detail_type_patterns"]) + "."))
    if x.get("stack_tables"):
        lines.append(q("DynamoDB table_name values declared in the service stack: " + ", ".join(x["stack_tables"]) + "."))
    if x.get("workers"):
        lines.append(q(f"{len(x['workers'])} worker directory/directories with handler.py."))
    return lines


def _split_frontmatter(text: str) -> tuple[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise ValueError("no frontmatter")
    return m.group(1), text[m.end():]


def _replace_extracted(fm: str, new_lines: list[str]) -> str:
    # provenance:\n  extracted:\n  - ...(continuation lines indented 4)\n  inferred:
    m = re.search(r"(\nprovenance:\n\s*extracted:\n)(.*?)(\n\s*inferred:)", fm, re.S)
    if not m:
        return fm
    indent = re.search(r"\n(\s*)extracted:", m.group(1)).group(1)
    item_indent = indent
    body = "\n".join(f"{item_indent}- {line}" for line in new_lines)
    return fm[: m.start(2)] + body + fm[m.end(2):]


def _wrap_legacy(body: str) -> str:
    if BEGIN in body:
        return body
    lines = body.split("\n")
    heads = [i for i, l in enumerate(lines) if l.startswith("## ")]
    start = next((i for i in heads if lines[i].startswith(LEGACY_HEADINGS)), None)
    if start is None:
        # No legacy block: insert markers after the Interpretation section (or after H1 blurb).
        anchor = next((i for i in heads if not lines[i].startswith("## Interpretation")), len(lines))
        return "\n".join(lines[:anchor] + [BEGIN, END, ""] + lines[anchor:])
    end = next((i for i in heads if i > start and not lines[i].startswith(LEGACY_HEADINGS)), len(lines))
    return "\n".join(lines[:start] + [BEGIN] + lines[start:end] + [END, ""] + lines[end:])


def refresh(check: bool) -> int:
    ev = _evidence()
    cons = _consumers()
    stale: list[str] = []
    for d, concept in domain_pages(OKF, "facts"):
        x = ev.get(d)
        if x is None:
            continue
        text = concept.read_text()
        fm, body = _split_frontmatter(text)
        new_fm = _replace_extracted(fm, render_extracted(d, x))
        body = _wrap_legacy(body)
        facts = render_facts(d, x, cons.get(d, []))
        new_body = re.sub(
            re.escape(BEGIN) + r".*?" + re.escape(END),
            lambda _: BEGIN + "\n" + facts + END,
            body,
            count=1,
            flags=re.S,
        )
        new = f"---\n{new_fm}\n---\n{new_body}"
        if new != text:
            stale.append(d)
            if not check:
                concept.write_text(new)
    if check:
        if stale:
            print(f"STALE structural facts in {len(stale)} domain concept(s): {', '.join(stale)}")
            print("Run: uv run --python 3.13 python tools/knowledge/refresh_structural_facts.py")
            return 1
        print("Structural facts current for all domain concepts.")
        return 0
    print(f"Refreshed structural facts in {len(stale)} domain concept(s): {', '.join(stale) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(refresh("--check" in sys.argv))

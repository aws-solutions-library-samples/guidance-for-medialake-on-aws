#!/usr/bin/env python3
"""Generate the user guide's node reference from the manifests.

One page per node under ``frontend/user-guide/10-node-reference/``, plus an index by
category. Everything on a page comes from a declaration that already exists — the
artifact README, the manifest's ``parameters`` / connections / execution pattern,
and every version's ``release.yaml`` — so the reference can never disagree with the
catalog. Hand-editing a generated page is a lint failure (G11).

    cd backend && uv run --extra dev python ../scripts/gen-node-reference.py           # write
    cd backend && uv run --extra dev python ../scripts/gen-node-reference.py --check   # diff only
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from extlint.discovery import Artifact, iter_artifacts  # noqa: E402

OUT = REPO_ROOT / "frontend" / "user-guide" / "10-node-reference"

CATEGORY_TITLES = {
    "trigger": "Triggers",
    "media_processing": "Media processing",
    "content_analysis": "Content analysis",
    "content_generation": "Content generation",
    "data_transformation": "Data transformation",
    "asset_operations": "Asset operations",
    "collections": "Collections",
    "entities": "Entities",
    "review": "Review",
    "third_party_integration": "Third-party integration",
    "flow": "Flow control",
    "transform": "Transform",
    "condition": "Conditions",
}


def _load(path: Path):
    return (
        json.loads(path.read_text(encoding="utf-8"))
        if path.suffix == ".json"
        else yaml.safe_load(path.read_text(encoding="utf-8"))
    )


def _md_cell(text) -> str:
    s = "" if text is None else str(text)
    return s.replace("|", "\\|").replace("\n", " ").strip()


def _fmt_default(v) -> str:
    """A default as a table cell. Escaped like any other cell: a ``|`` or a newline in a
    string default would otherwise split the row."""
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False)
        return f"`{_md_cell(s[:60])}…`" if len(s) > 60 else f"`{_md_cell(s)}`"
    if isinstance(v, bool):
        return "`true`" if v else "`false`"
    return f"`{_md_cell(v)}`"


def _parameters_table(params: list[dict], depth: int = 0) -> list[str]:
    rows: list[str] = []
    for p in params:
        mode = p.get("input_mode", "config")
        typ = p["type"] + (" (integer)" if p.get("integer") else "")
        name = ("&nbsp;&nbsp;" * depth) + f"`{p['name']}`"
        rows.append(
            f"| {name} | {_md_cell(p.get('label', ''))} | `{typ}` | {mode} | {_fmt_default(p.get('default'))} | {_md_cell(p.get('help', ''))} | {_md_cell(p.get('description', ''))} |"
        )
        if p.get("children"):
            rows.extend(_parameters_table(p["children"], depth + 1))
    return rows


def _readme_body(artifact: Artifact) -> str:
    if not artifact.readme.is_file():
        return ""
    lines = artifact.readme.read_text(encoding="utf-8").splitlines()
    # Same H1 pattern G7 accepts (leading whitespace tolerated), so a README that
    # passes the gate never leaves a duplicate title on the generated page.
    if lines and re.match(r"\s*# .+", lines[0]):
        lines = lines[1:]
    # demote headings so they nest under this page's H1/H2s
    out = []
    for ln in lines:
        m = re.match(r"^(#{1,5}) (.*)$", ln)
        out.append(f"#{m.group(1)} {m.group(2)}" if m else ln)
    return "\n".join(out).strip()


def render_node(artifact: Artifact) -> tuple[str, str, str]:
    """(category, title, markdown) for one node."""
    newest = artifact.versions[-1]
    m = _load(newest.manifest)
    title = m.get("title", artifact.artifact_id)
    category = m.get("category", "other")
    parts: list[str] = [f"# {title}", ""]
    parts += [
        f"`{artifact.artifact_id}` · latest **{newest.version}** · runs as `{m.get('execution_pattern', '')}`",
        "",
    ]
    if m.get("summary"):
        # The panel's one-line header summary.
        parts += [" ".join(str(m["summary"]).split()), ""]
    if m.get("description"):
        # One line: a blockquote ends at the first newline, which would drop the rest.
        parts += [f"> {' '.join(str(m['description']).split())}", ""]
    body = _readme_body(artifact)
    if body:
        parts += [body, ""]

    conns = m.get("connections") or {}
    for side, heading in (("inputs", "Inputs"), ("outputs", "Outputs")):
        rows = conns.get(side) or []
        if rows:
            parts += [f"## {heading}", "", "| Handle | Types | Description |", "|---|---|---|"]
            for r in rows:
                req = " *(required)*" if r.get("required") else ""
                parts.append(
                    f"| `{r.get('name')}`{req} | {', '.join(r.get('types') or [])} | {_md_cell(r.get('description') or r.get('label') or '')} |"
                )
            parts.append("")

    params = m.get("parameters") or []
    if params:
        parts += [
            "## Parameters",
            "",
            "Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.",
            "",
            "| Name | Label | Type | Mode | Default | Help | Description |",
            "|---|---|---|---|---|---|---|",
        ]
        parts += _parameters_table(params)
        parts.append("")

    parts += ["## Versions", "", "| Version | Released | Change | Notes |", "|---|---|---|---|"]
    for v in reversed(artifact.versions):
        ry = v.release_yaml
        if ry.is_file():
            rel = yaml.safe_load(ry.read_text(encoding="utf-8")) or {}
            notes = str(rel.get("notes", "")).strip().splitlines()
            first = next(
                (
                    ln.strip()
                    for ln in notes
                    if ln.strip() and not ln.strip().startswith("(Backfilled")
                ),
                "",
            )
            kind = rel.get("change_kind", "")
            if rel.get("breaking"):
                kind = f"**{kind}**"
            parts.append(
                f"| `{v.version}` | {rel.get('released_at', '')} | {kind} | {_md_cell(first)} |"
            )
        else:
            parts.append(f"| `{v.version}` | | | |")
    parts.append("")
    parts += [
        "---",
        "",
        "*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*",
        "",
    ]
    return category, title, "\n".join(parts)


def render_all() -> dict[Path, str]:
    pages: dict[Path, str] = {}
    by_cat: dict[str, list[tuple[str, str, str]]] = {}
    for artifact in iter_artifacts(REPO_ROOT / "extensions"):
        if artifact.family != "node":
            continue
        category, title, md = render_node(artifact)
        pages[OUT / f"{artifact.artifact_id}.md"] = md
        newest = artifact.versions[-1]
        m = _load(newest.manifest)
        by_cat.setdefault(category, []).append(
            (title, artifact.artifact_id, m.get("summary") or m.get("description", ""))
        )

    index = [
        "# Node reference",
        "",
        "Every node you can place on the canvas, grouped by category. Each page is generated from the node's manifest and release records.",
        "",
    ]
    for cat in sorted(by_cat, key=lambda c: (c not in CATEGORY_TITLES, CATEGORY_TITLES.get(c, c))):
        index += [
            f"## {CATEGORY_TITLES.get(cat, cat.replace('_', ' ').title())}",
            "",
            "| Node | What it does |",
            "|---|---|",
        ]
        for title, node_id, desc in sorted(by_cat[cat]):
            index.append(f"| [{title}]({node_id}.md) | {_md_cell(desc)} |")
        index.append("")
    index += ["---", "", "*Generated by `scripts/gen-node-reference.py` (`make gen-docs`).*", ""]
    pages[OUT / "index.md"] = "\n".join(index)
    return pages


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the committed pages differ from the generated ones",
    )
    args = ap.parse_args(argv)
    pages = render_all()
    stale: list[Path] = []
    for path, content in pages.items():
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            stale.append(path)
    extra = [p for p in OUT.glob("*.md") if p not in pages] if OUT.is_dir() else []
    if args.check:
        for p in stale:
            print(f"stale: {p.relative_to(REPO_ROOT)}")
        for p in extra:
            print(f"orphan: {p.relative_to(REPO_ROOT)}")
        return 1 if (stale or extra) else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for path, content in pages.items():
        path.write_text(content, encoding="utf-8")
    for p in extra:
        p.unlink()
    print(
        f"wrote {len(pages)} pages to {OUT.relative_to(REPO_ROOT)} ({len(stale)} changed, {len(extra)} removed)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

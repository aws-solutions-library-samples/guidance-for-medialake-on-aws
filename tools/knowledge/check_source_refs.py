#!/usr/bin/env python3
"""Check that OKF ``sources[].resource`` paths and file-like relationship targets resolve.

For every OKF concept, verifies that each relative ``sources[].resource`` and each ``documented_by`` /
``implements`` relationship ``target`` that looks like a repo-relative path exists on disk.

``resource_refs`` are NOT filesystem-checked (they are AWS/logical resources); they are reported
as an informational count only.

Exit non-zero if any referenced path is missing. Runs in CI / pre-commit alongside validate_okf.py.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

try:
    import yaml
except ImportError:  # pragma: no cover
    print("PyYAML is required: pip install pyyaml", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
OKF_ROOT = REPO_ROOT / "openwiki"
SKIP = {"index.md", "log.md"}
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
PATHLIKE = re.compile(r"[/.]")  # contains a slash or a dot => treat as a path


def parse_frontmatter(text: str):
    m = FRONTMATTER_RE.match(text)
    return yaml.safe_load(m.group(1)) if m else None


def looks_like_path(s: str) -> bool:
    return bool(PATHLIKE.search(s)) and not s.startswith(("http://", "https://"))


def main() -> int:
    if not OKF_ROOT.exists():
        print(f"OKF root not found: {OKF_ROOT}", file=sys.stderr)
        return 2

    missing: list[str] = []
    resource_ref_count = 0
    checked_paths = 0

    for path in sorted(OKF_ROOT.rglob("*.md")):
        if path.name in SKIP:
            continue
        fm = parse_frontmatter(path.read_text(encoding="utf-8"))
        if not isinstance(fm, dict):
            continue
        rel = path.relative_to(REPO_ROOT)

        for src in fm.get("sources") or []:
            res = src.get("resource", "") if isinstance(src, dict) else ""
            if not res or res.startswith(("http://", "https://")):
                continue
            if res.startswith("repo://"):
                # OpenWiki writes repo:// resources as URIs, so a TanStack route file
                # (`$assetId.tsx`) arrives as `%24assetId.tsx`.
                target = REPO_ROOT / unquote(res[len("repo://") :].split("#")[0])
                if not target.exists():
                    missing.append(f"{rel}: sources[].resource not found: {res}")
                continue
            raw = str(res).split("#")[0].rstrip("/")
            target = (OKF_ROOT / raw.lstrip("/")) if raw.startswith("/") else (path.parent / raw)
            # allow glob-ish trailing ** by checking the parent directory
            if raw.endswith("**"):
                target = Path(str(target)[:-2].rstrip("/"))
            checked_paths += 1
            if not target.resolve().exists():
                missing.append(
                    f"{rel}: sources[].resource does not resolve from the concept: "
                    f"'{res}' -> '{target.resolve()}'"
                )

        for r in fm.get("relationships") or []:
            if not isinstance(r, dict):
                continue
            if r.get("type") in {"documented_by", "implements"}:
                tgt = str(r.get("target", ""))
                if looks_like_path(tgt):
                    probe = tgt.split("#")[0]
                    checked_paths += 1
                    if not (REPO_ROOT / probe).exists():
                        missing.append(f"{rel}: relationship target path does not exist: '{tgt}'")

        resource_ref_count += len(fm.get("resource_refs") or [])

    print(
        f"Checked {checked_paths} path reference(s); "
        f"{resource_ref_count} resource_ref(s) recorded (not filesystem-checked)."
    )
    if missing:
        print(f"\nSource-reference check FAILED with {len(missing)} dangling reference(s):\n")
        for m in missing:
            print(f"  - {m}")
        return 1
    print("Source-reference check passed: no dangling sources[].resource or file targets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

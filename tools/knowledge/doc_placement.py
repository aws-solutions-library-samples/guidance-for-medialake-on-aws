#!/usr/bin/env python3
"""Keep documentation in one home, and map the documents that must live beside their code.

`check`   fails when a tracked Markdown file sits outside the allowed homes (so a new prose tree
          cannot start silently), when a removed tree comes back (`_bmad-output/`, `.kiro/specs/`,
          `.kiro/steering/`), or when `openwiki/indexes/documentation-map.md` is stale.
`refresh` rewrites `openwiki/indexes/documentation-map.md` from `git ls-files`.

Where things go is described in AGENTS.md ("Where documentation lives — one home").
"""

from __future__ import annotations

import fnmatch
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from public_export import is_published  # noqa: E402
MAP = REPO / "openwiki/indexes/documentation-map.md"

# Markdown is allowed only here. Anything else is either knowledge (-> openwiki/) or noise.
ALLOWED = (
    "openwiki/**",
    "README.md", "*/README.md", "**/README.md",
    "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "CHANGELOG.md", "SECURITY.md", "CODE_OF_CONDUCT.md",
    ".agents/**",                       # shared agent skills and role briefs
    ".gitlab/**",                       # MR templates
    ".github/**",                       # GitHub pull request and issue templates
    "docs/releases/**", "docs/release-notes/**",
    "frontend/user-guide/**",           # ships with the app
    "extensions/**",                    # self-contained extension packages (README, AUTHORING, prompts)
    "contracts/**",                     # contract docs beside their schemas
    "qa/**",                            # QA intent specs and their notes
    "results/**", "deploy-validation/**",  # validation evidence bundles (artefacts, not docs)
    "aidlc/**",                         # workflow record that tooling writes and reads (evidence)
    "infra/custom_resources/platform_seeder/bundle/**",  # seeded skills and agent instructions (data)
)
FORBIDDEN = {
    "_bmad-output/": "BMAD was removed; planning output does not belong in the repository",
    "_bmad/": "BMAD was removed",
    ".kiro/specs/": "specs are not kept under .kiro/ (see AGENTS.md, design workflow)",
    ".kiro/steering/": "agent rules live in AGENTS.md; knowledge in openwiki/",
    ".skills/": "shared skills live in .agents/skills/",
}

GROUPS = (
    ("User guide (ships with the frontend)", "frontend/user-guide/**"),
    ("Extension authoring guides", "extensions/*/AUTHORING.md"),
    ("Extension package READMEs", "extensions/**/README.md"),
    ("Contract documentation", "contracts/**"),
    ("Machine-readable API schemas", "docs/api/**"),
    ("Release process and notes", "docs/releases/**"),
    ("Release-note fragments", "docs/release-notes/**"),
    ("QA intent specs", "qa/**"),
    ("Validation evidence bundles (artefacts, not documentation)", "results/**"),
    ("Validation evidence bundles (artefacts, not documentation) ", "deploy-validation/**"),
    ("Agent skills and role briefs", ".agents/**"),
    ("Package and directory READMEs", "**/README.md"),
)
LIST_LIMIT = 40  # groups larger than this are summarised per top-level directory


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    return [f for f in out.splitlines() if f and not (REPO / f).is_symlink()]


def match(path: str, pattern: str) -> bool:
    if fnmatch.fnmatch(path, pattern):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatch(path, pattern[3:])


def violations(files: list[str]) -> list[str]:
    out = []
    for f in files:
        for prefix, why in FORBIDDEN.items():
            if f.startswith(prefix):
                out.append(f"{f}: {why}")
                break
        else:
            if f.endswith(".md") and not any(match(f, p) for p in ALLOWED):
                out.append(f"{f}: Markdown outside the documentation homes — move it into openwiki/ "
                           "(knowledge: domains/concepts; history: records/) or delete it")
    return out


def render(files: list[str]) -> str:
    # The map lists only what the public tree has, so it is the same in both trees.
    files = [f for f in files if is_published(f)]
    seen: set[str] = set()
    sections = []
    for title, pattern in GROUPS:
        docs = [f for f in files if match(f, pattern) and f not in seen
                and (f.endswith(".md") or pattern.startswith("docs/api"))]
        if pattern in ("results/**", "deploy-validation/**"):
            docs = [f for f in files if match(f, pattern) and f not in seen]
        if not docs:
            continue
        seen.update(docs)
        lines = [f"## {title.strip()}", ""]
        if len(docs) > LIST_LIMIT:
            per = defaultdict(int)
            for d in docs:
                per["/".join(d.split("/")[:2])] += 1
            lines.append(f"{len(docs)} files:")
            lines.append("")
            lines += [f"* `{k}/` - {n} files" for k, n in sorted(per.items())]
        else:
            lines += [f"* `{d}`" for d in sorted(docs)]
        sections.append("\n".join(lines))
    head = """---
type: Reference
title: Documentation map (documents that live beside their code)
description: Every tracked document outside the bundle, by kind; generated from git ls-files by doc_placement.py.
status: stable
generated:
  by: process:doc-placement
  at: '2026-10-06T20:00:00+00:00'
---
# Documentation map

The bundle is the repository's one documentation home. A few kinds of document must stay beside
the code they describe (they ship with it, or tooling reads them); this page lists them so the
bundle still reaches everything. It is regenerated by `tools/knowledge/knowledge.sh refresh`
(`tools/knowledge/doc_placement.py`); `knowledge.sh check` fails when it is stale or when Markdown
appears outside these homes. Placement rules: "Where documentation lives" in `AGENTS.md`.

"""
    return head + "\n\n".join(sections) + "\n"


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    files = tracked()
    text = render(files)
    if mode == "refresh":
        MAP.write_text(text)
        print(f"documentation map: {MAP.relative_to(REPO)} refreshed")
        return 0
    errs = violations(files)
    if not MAP.exists() or MAP.read_text() != text:
        errs.append(f"{MAP.relative_to(REPO)} is stale — run tools/knowledge/knowledge.sh refresh")
    for e in errs:
        print(e)
    print(f"documentation placement: {'FAILED, ' + str(len(errs)) + ' issue(s)' if errs else 'ok'}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Check that what the prose *names* still exists in the code.

Scans every `openwiki/**/*.md` (excluding generated regions, which their own
generators keep current) for four kinds of reference inside backticks:

* **paths** — `backend/src/x/y.py`, `layers/...`, `infra/...`, `frontend/src/...`,
  `contracts/...`, `extensions/...`, `scripts/...`, `tools/...` — the file or directory must exist;
* **line anchors** — `path.py:123`, `path.py:10-20`, `path.py#L10-L20` — the lines must exist;
* **routes** — `GET /assets/{id}` style mentions — must match a route in a generated API table
  (`{x}` and `<x>` are treated as the same parameter);
* **identifiers** — snake_case / camelCase names with a call or definition shape
  (`resolve_prompt_id`, `policyRefusal()`) — must appear somewhere in source.

Paths are resolved against the repo root; a path that only exists relative to a domain
(`api/routes/location.py` inside `openwiki/domains/entities/`) is resolved against that domain's
`backend/src/<domain>/` as well.

Historical text is exempt: findings marked RESOLVED, and quoted pre-change code in review
reports, legitimately name things that no longer exist. Those files/sections are listed in
EXEMPT_* below.

A page the public export ships is checked against the public tree only (``public_export``):
it may not name or link to a path the export removes, because on GitHub that path is absent.
Its Markdown links must also be relative and resolve (**links**); a bundle-root link such as
``](/concepts/x.md)`` resolves to the repository root on GitHub, not to the bundle.

Usage:
    check_prose_refs.py            # report, exit 1 on any broken path/line/route
    check_prose_refs.py --strict   # also fail on unknown identifiers
    check_prose_refs.py --json     # machine-readable report
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from domain_pages import domain_pages  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from public_export import is_published  # noqa: E402
ROOTS = ("backend/", "layers/", "infra/", "frontend/", "contracts/", "extensions/", "scripts/",
         "tools/", "docs/", ".gitlab/", ".kiro/", "openwiki/", "openwiki/")
GENERATED = re.compile(r"<!-- generated:[a-z:-]+:begin -->.*?<!-- generated:[a-z:-]+:end -->", re.S)
FENCE = re.compile(r"```.*?```", re.S)
TICK = re.compile(r"`([^`\n]{2,200})`")
PATH_LINE = re.compile(r"^(?P<p>[\w./-]+\.[A-Za-z0-9]+)(?:(?::|#L)(?P<a>\d+)(?:(?:-L?|–)(?P<b>\d+))?)?$")
ROUTE = re.compile(r"^(GET|POST|PUT|PATCH|DELETE)\s+(/[^\s`]*)$")
IDENT = re.compile(r"^(?:[A-Za-z_][\w.]*\.)?([a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z]+(?:[A-Z][a-z0-9]+)+)(?:\(\))?$")

# Files whose content is historical by design (review snapshots, the legacy-doc disposition
# table, the append-only log). Findings in open-findings.md that are RESOLVED are also exempt.
EXEMPT_FILES = {
    "openwiki/log.md",
    "openwiki/indexes/legacy-document-disposition.md",
}
EXEMPT_DIRS = ("openwiki/reviews/", "openwiki/records/")  # records: migrated history, not verified


# backend/tests: shared test helpers (shipped_templates.py) are named in runbooks.
_CODE_BASES = ("backend/src", "backend/tests", "layers", "infra", "frontend/src", "scripts", "tools",
               "extensions", "contracts", ".gitlab")
# .sh: the CI scripts' functions and variables are named in runbook-ci.md.
_CODE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".mjs", ".java", ".rs", ".json", ".yaml", ".yml",
                  ".sh")
_IDENT_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TRACKED: set[str] | None = None
_TRACKED_DIRS: set[str] | None = None
#: When True, lookups see only the paths the public tree has (set while checking a published page).
_PUBLIC = False
_PUBLIC_CACHE: dict[str, object] = {}


def _tracked() -> tuple[set[str], set[str]]:
    full = _tracked_all()
    if not _PUBLIC:
        return full
    if "tracked" not in _PUBLIC_CACHE:
        files = {f for f in full[0] if is_published(f)}
        dirs = {d for d in full[1] if is_published(d)}
        _PUBLIC_CACHE["tracked"] = (files, dirs)
    return _PUBLIC_CACHE["tracked"]  # type: ignore[return-value]


def _tracked_all() -> tuple[set[str], set[str]]:
    """Tracked files and every directory that contains one (repo-relative, POSIX).

    The check reads only what git tracks. Walking the filesystem pulled in local
    virtualenvs and caches (``infra/.venv``, per-domain ``.venv`` under backend/src):
    ~550 MB of third-party code on a machine that had run the tests, a 6.5 GB peak,
    and a reference to an untracked file passing locally that CI then fails.
    """
    global _TRACKED, _TRACKED_DIRS
    if _TRACKED is None:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout
        files = {f for f in out.decode("utf-8", "replace").split("\0") if f}
        dirs: set[str] = set()
        for f in files:
            parent = f.rsplit("/", 1)[0] if "/" in f else ""
            while parent and parent not in dirs:
                dirs.add(parent)
                parent = parent.rsplit("/", 1)[0] if "/" in parent else ""
        _TRACKED, _TRACKED_DIRS = files, dirs
    return _TRACKED, _TRACKED_DIRS


def _is_tracked(path: pathlib.Path) -> bool:
    files, dirs = _tracked()
    try:
        rel = pathlib.Path(os.path.normpath(path)).relative_to(REPO).as_posix()
    except ValueError:
        return False
    return rel in files or rel in dirs


def _code_identifiers() -> set[str]:
    """Every identifier-shaped token in tracked code, plus directory names (streamed per file)."""
    files, dirs = _tracked()
    names: set[str] = set()
    for f in files:
        if f.startswith(_CODE_BASES) and f.endswith(_CODE_SUFFIXES) or f in (".gitlab-ci.yml", "Makefile"):
            try:
                names.update(_IDENT_TOKEN.findall((REPO / f).read_text(errors="ignore")))
            except OSError:
                pass
    for d in dirs:
        if d.startswith(("backend/src", "infra", "layers", "extensions")):
            names.update(_IDENT_TOKEN.findall(d.rsplit("/", 1)[-1]))
    return names


def _routes() -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for _, c in domain_pages(REPO / "openwiki", "api"):
        for m in re.finditer(r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)` \|", c.read_text(), re.M):
            out.add((m.group(1), _norm_route(m.group(2))))
    return out


def _snake(name: str) -> str:
    """The snake_case spelling of a camelCase wire name: request models alias every
    snake_case field to camelCase (``BaseRequest``), so ``rotationType`` is ``rotation_type``."""
    return re.sub(r"(?<=[a-z0-9])([A-Z])", lambda m: "_" + m.group(1).lower(), name)


def _norm_route(path: str) -> str:
    path = path.split("?")[0].rstrip("/") or "/"
    path = re.sub(r"^/v1(?=/)", "", path)
    return re.sub(r"[{<][^}>]+[}>]", "{}", path)


_ALIASES = {
    "shared_utilities/": "layers/shared-utilities/python/shared_utilities/",
    "medialake_node_core/": "layers/node-middleware-python/python/medialake_node_core/",
    "node_middleware/": "layers/node-middleware-python/python/node_middleware/",
    "constructs/": "infra/constructs/",
    "stacks/": "infra/stacks/",
    "tests/": "backend/tests/",
    "interface-agent/": "extensions/agents/interface-agent/",
}
_SUFFIX_INDEX: dict[str, list[pathlib.Path]] | None = None


def _suffix_matches(ref: str, domain: str | None) -> list[pathlib.Path]:
    """Files under backend/src whose path ends with ``ref`` (optionally within ``domain``)."""
    global _SUFFIX_INDEX
    if _SUFFIX_INDEX is None:
        _SUFFIX_INDEX = {}
        for rel in _tracked_all()[0]:
            if rel.startswith("backend/src/"):
                f = REPO / rel
                _SUFFIX_INDEX.setdefault(f.name, []).append(f)
    hits = [f for f in _SUFFIX_INDEX.get(pathlib.PurePosixPath(ref).name, [])
            if f.as_posix().endswith("/" + ref) and _is_tracked(f)]
    if domain:
        scoped = [f for f in hits if f.is_relative_to(REPO / "backend/src" / domain)]
        if scoped:
            return scoped
    return hits


#: Files that exist only while a tool is running; prose may name them and they are never tracked.
_TRANSIENT = {"openwiki/.run.json"}


def _resolve(ref: str, md: pathlib.Path) -> pathlib.Path | None:
    if ref in _TRANSIENT:
        return REPO / ref
    domain = md.parent.name if md.is_relative_to(REPO / "openwiki/domains") else None
    cands = [REPO / ref, REPO / "backend/src" / ref]
    if domain:
        cands.append(REPO / "backend/src" / domain / ref)
    for k, v in _ALIASES.items():
        if ref.startswith(k):
            cands.append(REPO / (v + ref[len(k):]))
    cands.append(md.parent / ref)
    for c in cands:
        if _is_tracked(c):
            return c
    hits = _suffix_matches(ref, domain)
    return hits[0] if len(hits) >= 1 else None


def _exempt_regions(md_rel: str, text: str) -> str:
    """Blank out text that is historical by design so it is not checked."""
    if md_rel == "openwiki/indexes/open-findings.md":
        # Resolved findings describe code that was replaced.
        text = re.sub(r"\n## F-\d+ — (?:RESOLVED|PARTIALLY RESOLVED).*?(?=\n## |\Z)", "\n", text, flags=re.S)
        # ...and findings whose dated status line records them as fully resolved on main.
        text = re.sub(r"\n## F-\d+\b[^\n]*\n\s*\*\*Status \([^)]*\): RESOLVED ON MAIN\.\*\*.*?(?=\n## |\Z)",
                      "\n", text, flags=re.S)
    # "Correction" and "withdrawn" notes quote the wrong claim on purpose.
    text = re.sub(r"(?im)^.*\b(withdrawn|false positive|previous(ly)?|replaced|was renamed|used to|were removed|was removed|gitignored|former|deleted|commented out|no longer)\b.*$", "", text)
    # Proposed-fix prose names things that do not exist yet by definition.
    text = re.sub(r"(?ims)^\*\*Fix[^*]*\*\*.*?(?=^\*\*|^## |\Z)", "", text)
    return text


LINK = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|!\[[^\]\n]*\]\(([^)\s]+)\)")


def _check_links(md: pathlib.Path, rel: str, text: str, report: dict) -> None:
    """Every intra-repository link is relative and resolves to a file the tree has."""
    for m in LINK.finditer(text):
        target = (m.group(1) or m.group(2) or "").strip("<>")
        if not target or target.startswith(("#", "http://", "https://", "mailto:", "repo://")):
            continue
        path = target.split("#", 1)[0].split("?", 1)[0]
        if not path:
            continue
        if path.startswith("/"):
            report["link"].append({"file": rel, "ref": f"{target} (bundle-root link; make it relative)"})
            continue
        if not _is_tracked(md.parent / path):
            report["link"].append({"file": rel, "ref": target})


def check() -> dict:
    global _PUBLIC
    routes = _routes()
    report: dict[str, list[dict]] = {"path": [], "line": [], "route": [], "identifier": [], "link": []}
    corpora: dict[bool, set[str]] = {}
    files = sorted((REPO / "openwiki").rglob("*.md"))
    for md in files:
        rel = md.relative_to(REPO).as_posix()
        if rel in EXEMPT_FILES or rel.startswith(EXEMPT_DIRS):
            continue
        _PUBLIC = is_published(rel)
        if _PUBLIC not in corpora:
            corpora[_PUBLIC] = _code_identifiers()
        corpus = corpora[_PUBLIC]
        raw = md.read_text()
        if _PUBLIC:
            _check_links(md, rel, GENERATED.sub("", FENCE.sub("", raw)), report)
        body = raw.split("\n---\n", 1)[1] if raw.startswith("---\n") and "\n---\n" in raw else raw
        body = FENCE.sub("", GENERATED.sub("", body))
        body = _exempt_regions(rel, body)
        for lineno, line in enumerate(body.split("\n"), 1):
            for m in TICK.finditer(line):
                tok = m.group(1).strip()
                pm = PATH_LINE.match(tok)
                if pm and (pm.group("p").startswith(ROOTS) or "/" in pm.group("p")):
                    ref = pm.group("p")
                    target = _resolve(ref, md)
                    if target is None:
                        if ref.startswith(ROOTS) or md.is_relative_to(REPO / "openwiki/domains"):
                            report["path"].append({"file": rel, "ref": tok})
                        continue
                    if pm.group("a") and target.is_file():
                        n = sum(1 for _ in target.open(errors="ignore"))
                        hi = int(pm.group("b") or pm.group("a"))
                        if hi > n:
                            report["line"].append({"file": rel, "ref": tok, "file_lines": n})
                    continue
                rm = ROUTE.match(tok)
                if rm and re.search(r"(?i)\b(meta|openai|provider|external|upstream)\b", line):
                    continue
                if rm:
                    verb, path = rm.group(1), _norm_route(rm.group(2))
                    placeholder_first = re.match(r"^/\{\}(/|$)", path)
                    if (verb, path) not in routes and path.startswith("/") and not placeholder_first:
                        report["route"].append({"file": rel, "ref": tok})
                    continue
                im = IDENT.match(tok)
                if im and len(im.group(1)) >= 6:
                    name = im.group(1)
                    if name not in corpus and _snake(name) not in corpus:
                        report["identifier"].append({"file": rel, "ref": tok})
    return report


def main() -> int:
    rep = check()
    if "--json" in sys.argv:
        print(json.dumps(rep, indent=1))
    else:
        for kind, items in rep.items():
            print(f"{kind}: {len(items)}")
            for it in items[:200]:
                extra = f" (file has {it['file_lines']} lines)" if "file_lines" in it else ""
                print(f"  {it['file']}: `{it['ref']}`{extra}")
    hard = rep["path"] or rep["line"] or rep["route"] or rep["link"]
    if "--strict" in sys.argv:
        hard = hard or rep["identifier"]
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())

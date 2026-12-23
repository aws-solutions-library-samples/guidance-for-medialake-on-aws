"""G12 — the guides do not rot: every example and every link in them checks out.

- every ``{{…}}`` in the user guide parses the way the pipelines resolver parses
  it (``namespace.path`` with a known namespace, or ``ref:kind.name``);
- every ``${…}`` is an identifier;
- every relative markdown link resolves to a guide page (and ``#anchor`` to a
  heading in it);
- every ``app:`` link targets a route that exists — ``/workflows/templates/<id>``
  additionally requires a shipped template with that id;
- every backticked ``…-trigger`` token is a shipped node id (these are always node
  ids in prose), and every ``10-node-reference/<id>.md`` link is a shipped node;
- the extension-author guide's file paths exist.
"""

from __future__ import annotations

import re

from . import common
from .common import GateResult
from .gates_release import Context

GUIDE = common.REPO_ROOT / "frontend" / "user-guide"
ROUTES = common.REPO_ROOT / "frontend" / "src" / "routes"

_REF = re.compile(r"(?<!\\)\{\{(.+?)\}\}")
_TVAR = re.compile(r"\$\{([^}]*)\}")
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_BACKTICK = re.compile(r"`([a-z][a-z0-9]*(?:-[a-z0-9]+)+)`")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)
_FENCE = re.compile(r"```.*?```", re.S)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REF_KINDS = {"prompt", "schema"}


def _slug(heading: str) -> str:
    s = heading.lower()
    s = re.sub(r"[`*_]", "", s)
    s = re.sub(r"[^a-z0-9\s-]", "", s)
    return re.sub(r"\s+", "-", s.strip())


def _namespaces() -> tuple[str, ...]:
    try:
        loaded = common.load_domain(
            "pipelines",
            "variable_resolver:NAMESPACES",
            "variable_resolver:MIDDLEWARE_NAMESPACES",
        )
        return tuple(loaded["NAMESPACES"]) + tuple(
            loaded.get("MIDDLEWARE_NAMESPACES") or ()
        )
    except Exception:  # noqa: BLE001 — fall back to the documented set
        return ("nodes", "prev", "vars", "env", "params", "ctx", "assets", "prompts")


def _route_paths() -> set[str]:
    """Route paths from the file-based router tree: ``/workflows/templates/$entryId`` etc."""
    out: set[str] = set()
    for p in ROUTES.rglob("*.tsx"):
        rel = p.relative_to(ROUTES).with_suffix("").as_posix()
        parts = [
            seg for seg in rel.split("/") if not seg.startswith("_") and seg != "index"
        ]
        # dotted segments are nested routes: "templates.$entryId" → templates/$entryId.
        # A dotted file can end in "index" ("schema.blocks.index" is /schema/blocks), so the
        # index and route markers are dropped after the split as well.
        flat: list[str] = []
        for seg in parts:
            flat.extend(seg.split("."))
        out.add("/" + "/".join(s for s in flat if s and s not in ("route", "index")))
    return out


def _route_matches(route: str, routes: set[str]) -> bool:
    path = route.split("#")[0].split("?")[0].rstrip("/") or "/"
    for candidate in routes:
        cparts, rparts = candidate.strip("/").split("/"), path.strip("/").split("/")
        if candidate == "/":
            cparts = []
        if path == "/":
            rparts = []
        if len(cparts) != len(rparts) and not (cparts and cparts[-1] == "$"):
            continue
        ok = True
        for c, r in zip(cparts, rparts, strict=False):
            if c == "$":
                return True
            if not (c.startswith("$") or c == r):
                ok = False
                break
        if ok and (len(cparts) == len(rparts) or (cparts and cparts[-1] == "$")):
            return True
    return False


def gate_g12_doc_examples(ctx: Context) -> GateResult:
    result = GateResult(
        "G12",
        "guide examples parse and every link, route, node id and template id named exists",
    )
    if not GUIDE.is_dir():
        result.add(GUIDE, "frontend/user-guide does not exist")
        return result

    namespaces = _namespaces()
    node_ids = {a.artifact_id for a in ctx.artifacts if a.family == "node"}
    template_ids = {
        a.artifact_id for a in ctx.artifacts if a.family in ("resource", "package")
    }
    routes = _route_paths()
    pages = {
        p.relative_to(GUIDE).with_suffix("").as_posix(): p for p in GUIDE.rglob("*.md")
    }
    headings: dict[str, set[str]] = {}
    for key, p in pages.items():
        headings[key] = {
            _slug(h) for h in _HEADING.findall(p.read_text(encoding="utf-8"))
        }

    for key, path in sorted(pages.items()):
        if key.startswith("10-node-reference/"):
            continue  # generated; G11 owns it
        text = path.read_text(encoding="utf-8")
        prose = _FENCE.sub("", text)
        result.checked += 1

        for m in _REF.finditer(text):
            inner = m.group(1).strip()
            if "…" in inner:
                continue  # an ellipsis placeholder in prose, never a real reference
            if inner.startswith("ref:"):
                kind = inner[4:].split(".", 1)[0]
                if kind not in _REF_KINDS:
                    result.add(
                        path,
                        f"{{{{{inner}}}}}: unknown ref kind {kind!r} (prompt|schema)",
                    )
                continue
            # Placeholders like <alias> / … in prose examples are allowed inside the path, not the namespace.
            ns = inner.split(".", 1)[0]
            if ns not in namespaces:
                line_start = text.rfind("\n", 0, m.start()) + 1
                line_end = text.find("\n", m.end())
                if (
                    "typo"
                    in text[line_start : line_end if line_end != -1 else None].lower()
                ):
                    continue  # a deliberately wrong example, labelled as such on its line
                result.add(
                    path,
                    f"{{{{{inner}}}}}: unknown namespace {ns!r}; one of {', '.join(namespaces)}",
                )

        for m in _TVAR.finditer(text):
            name = m.group(1).strip()
            if (
                name
                and name != "…"
                and not _IDENT.match(name)
                and not name.startswith("<")
            ):
                result.add(path, f"${{{name}}}: not an identifier")

        for m in _LINK.finditer(text):
            href = m.group(1)
            if href.startswith("app:"):
                route = href[4:]
                if not _route_matches(route, routes):
                    result.add(path, f"app:{route}: no such route")
                tm = re.match(
                    r"^/workflows/templates/([a-z0-9-]+)$", route.split("#")[0]
                )
                if tm and tm.group(1) not in template_ids:
                    result.add(
                        path, f"app:{route}: no shipped template {tm.group(1)!r}"
                    )
                continue
            if re.match(r"^[a-z][a-z0-9+.-]*:", href):
                continue  # external
            target, _, anchor = href.partition("#")
            if target:
                base = key.rsplit("/", 1)[0] if "/" in key else ""
                parts = base.split("/") if base else []
                for seg in target.replace(".md", "").split("/"):
                    if seg == "..":
                        parts and parts.pop()
                    elif seg not in (".", ""):
                        parts.append(seg)
                resolved = "/".join(parts)
                if resolved not in pages:
                    result.add(path, f"link {href!r}: no guide page {resolved!r}")
                    continue
                if anchor and anchor not in headings.get(resolved, set()):
                    result.add(
                        path, f"link {href!r}: no heading #{anchor} in {resolved}"
                    )
                rm = re.match(r"^10-node-reference/([a-z0-9-]+)$", resolved)
                if rm and rm.group(1) != "index" and rm.group(1) not in node_ids:
                    result.add(path, f"link {href!r}: no shipped node {rm.group(1)!r}")
            elif anchor and anchor not in headings.get(key, set()):
                result.add(path, f"link {href!r}: no heading #{anchor} on this page")

        for m in _BACKTICK.finditer(prose):
            token = m.group(1)
            if token.endswith("-trigger") and token not in node_ids:
                result.add(
                    path, f"`{token}` reads as a node id but no such node is shipped"
                )

    # Extension-author guide: every backticked path that looks like a repo path must exist.
    for guide in [
        common.REPO_ROOT / "extensions" / "README.md",
        *(common.REPO_ROOT / "extensions").glob("*/AUTHORING.md"),
    ]:
        if not guide.is_file():
            continue
        result.checked += 1
        text = _FENCE.sub("", guide.read_text(encoding="utf-8"))
        for m in re.finditer(
            r"`((?:extensions|scripts|layers|infra|backend|docs)/[A-Za-z0-9_./<>*-]+)`",
            text,
        ):
            rel = m.group(1)
            if any(ch in rel for ch in "<>*"):
                continue  # a pattern, not a path
            if not (common.REPO_ROOT / rel).exists():
                result.add(guide, f"`{rel}` does not exist")
    return result

"""Guardrail: the per-tenant content indexes have exactly one path, and every
by-query request names its kind.

THE TWO RULES
-------------
* **Rule (a), one path.** An OpenSearch call that names one of the three families
  (``assets_{t}``, ``entities_{t}``, ``vectors_{t}``, with the ``segments_{t}_*`` aliases
  of the assets family), one of their aliases or one of their patterns goes through
  ``shared_utilities.content_indexes``. Index administration goes through its admin
  helpers too: ``tenant_index.py``, the reconcilers, the deploy custom resources (21.9),
  ``derive_bindings``' field-mapping read (24.4) and the platform console's vector-index
  listing (23.1). The one sanctioned raw call is a **by-id write**, which design 20.5
  item 1 routes through ``resolve_write_target`` and then
  :func:`~shared_utilities.content_indexes.assert_document_matches`, so the module keeps
  its own ``client.index`` / ``client.bulk`` call with a target ``content_indexes`` built.
* **Rule (b), the kind term.** A ``search``, ``count``, aggregation,
  ``delete_by_query``, ``update_by_query``, ``_reindex`` or k-NN body carries its
  ``document_kind`` term (for vectors, its ``vector_field`` term). Through
  ``content_indexes`` that means passing the kind; in a module that still sends its own
  body it means the term is in the body, and in a k-NN body it means the term is inside
  ``knn.filter`` and not in an outer ``bool`` (20.5 item 4). By-id writes are not
  by-query operations and are covered by ``assert_document_matches`` instead (item 6).

WHY BOTH RULES EXIST — THE ENGINE FACTS BEHIND THEM
---------------------------------------------------
The U0 sandbox measured the asymmetry on OpenSearch 3.3 (tasks.md section 7): an alias
filter **does** apply to a search, a ``count``, a ``delete_by_query``, an
``update_by_query``, a point-in-time and a scroll sent through that alias, and does
**not** apply to a ``get`` by id or to a by-id write. So neither rule implies the other:

* Routing through ``content_indexes`` (rule a) does not by itself scope a request to one
  kind, because the only family alias that carries a filter is ``segments_{t}_*``
  (20.3), and 20.5 item 5 says nothing may rely on an alias filter anyway. The explicit
  term (rule b) is what scopes a by-query request.
* The explicit term in a body does not help a by-id write or a ``get``, where no filter
  and no query is evaluated at all. ``assert_document_matches`` is what scopes those,
  and only rule (a) can require it, because there is no body to inspect.

:func:`test_the_engine_asymmetry_the_two_rules_answer` holds that distinction as a
fixture pair, so a later reader cannot collapse the two rules into one.

WHAT COUNTS
-----------
* **Where it looks.** ``backend/src`` and the shared layer's ``shared_utilities``
  package, minus :data:`THE_ONE_PATH` (``content_indexes.py`` is the path, not an
  exception to it) and minus dependency trees (:func:`_is_vendored`). The deploy custom
  resources are ``deploy_handler`` entries in the reconcilers' own packages under
  ``backend/src`` (21.9), so they are in scope here.
* **Granularity is the module**, as in ``test_governed_writes``: a module that names a
  family index in a call is the offender, because the module is where the fix goes.
  Findings carry the line and the operation, so a long module says which call.
* **Naming a family** is decided per call, from the call's own arguments
  (:func:`_expr_names_a_family`): a name-shaped string, an environment default, a local
  or module constant, a same-module helper that returns one, or a name built by a module
  whose job is building family names (:data:`FAMILY_NAME_MODULES`). Today's names
  (``asset-search-write``, ``entities-0001``, ``vec-osm-*`` …) count as well as the v3
  ones. Docstrings and bare string statements are never evidence, so prose about an
  index does not make a call a finding, and comments are not in the AST at all. A module
  that hands a family name to a same-domain helper owns the helper's call, one level
  deep, because it chose the index.
* **What the guard cannot see**, and deliberately does not guess: an index named by data
  it cannot read — an operator's request parameter on the platform console's query
  route, a vector route target out of a DynamoDB record. Such a call names no family
  statically, so it is not a finding; if it were, a module could never leave the
  allowlist, because no edit can make an operator's parameter static.
* **An OpenSearch call** is a call of one of the operation names in
  :data:`BY_QUERY_OPS`, :data:`BY_ID_WRITE_OPS`, :data:`BY_ID_READ_OPS` or
  :data:`ADMIN_OPS` on a receiver that looks like an OpenSearch client (a name or
  factory call with ``client`` or ``opensearch`` in it, or one of the client's
  namespaces such as ``.indices``), **and** that names an index: an ``index=`` or
  ``name=`` argument, or a body, which either names the index itself (``bulk``,
  ``msearch``, ``_reindex``) or omits it and so hits every index. A call that names no
  index is a cluster-level call -- ``cluster.get_settings``, ``nodes.stats``,
  ``cat.shards`` for the capacity reading of 22.2 -- and is not this guard's business.
* **Going through ``content_indexes``** means the called function resolves, through the
  module's imports, into ``shared_utilities.content_indexes`` or into
  ``shared_utilities.tenant_index``, the admin facade that is itself built on those
  helpers (20.5 item 10). A local function of the same name does not count.

THE ALLOWLIST
-------------
:data:`ALLOWLIST` is branch-only and may only shrink (tasks.md section 1). U4 creates it
holding exactly today's offenders; U5 to U8 remove their entries as they convert each
module, and the last Phase D task empties it, so the MR ships with no exceptions.
An entry that no longer breaks a rule fails :func:`test_the_allowlist_only_shrinks`
until it is removed, so the list cannot rot.
"""

from __future__ import annotations

import ast
import functools
import os
import pathlib
import re
import textwrap
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import pytest

# backend/tests/guardrails/<this file> -> parents[3] is the repo root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SHARED_UTILITIES = "layers/shared-utilities/python/shared_utilities"

#: The trees the guard reads, each with the repo-relative prefix its findings carry.
TREES: tuple[tuple[str, str], ...] = (
    ("backend/src", "backend/src"),
    (SHARED_UTILITIES, SHARED_UTILITIES),
)

#: ``content_indexes`` is the one path to the families, so it is not an offender in it.
THE_ONE_PATH = f"{SHARED_UTILITIES}/content_indexes.py"

#: Directory names that hold code we did not write. The domain-test runner creates
#: ``backend/src/auth/custom_authorizer/.venv``, so the tree can reach site-packages,
#: whose OpenSearch calls no author of this repo could act on. Same filter and same
#: reasoning as ``test_no_unscoped_tenant_scan``.
_VENDORED_DIR_NAMES: frozenset[str] = frozenset(
    {".venv", "venv", ".tox", ".nox", "site-packages", "node_modules", "__pycache__"}
)


def _is_vendored(path: pathlib.Path) -> bool:
    """Whether ``path`` sits in a dependency or virtualenv tree rather than our source."""
    return any(part in _VENDORED_DIR_NAMES for part in path.parts)


@functools.cache
def _source_files(root: str) -> tuple[pathlib.Path, ...]:
    """Every non-vendored ``.py`` file under ``root``, sorted.

    The same set as ``rglob("*.py")`` filtered by :func:`_is_vendored`, but the vendored
    directories are PRUNED rather than walked and then discarded. That is not a
    micro-optimisation: the domain-test runner creates
    ``backend/src/auth/custom_authorizer/.venv``, so ``backend/src`` holds about 8,700
    ``.py`` files of which about 7,000 are site-packages. Walking them cost ~20 s of
    every scan, and three tests scan the real tree, which put this module over the 120 s
    per-test timeout in ``backend/pyproject.toml`` and made it flake.
    """
    found: list[pathlib.Path] = []
    for directory, subdirectories, filenames in os.walk(root):
        subdirectories[:] = [name for name in subdirectories if name not in _VENDORED_DIR_NAMES]
        found.extend(pathlib.Path(directory) / name for name in filenames if name.endswith(".py"))
    return tuple(sorted(found))


#: The modules a family-named call may go through: the one path, and the admin facade
#: that is built on it (20.5 item 10).
SANCTIONED_MODULES: tuple[str, ...] = (
    "shared_utilities.content_indexes",
    "shared_utilities.tenant_index",
)

RULE_ONE_PATH = "20.5 rule (a): a family-named OpenSearch call outside content_indexes"
RULE_KIND_TERM = (
    "20.5 rule (b): a by-query body without its kind term, or a by-id write "
    "without assert_document_matches"
)

#: Branch-only; may only shrink. Repo-relative path -> the unit that removes it. U8
#: empties and deletes this list, so the release ships with no exceptions.
ALLOWLIST: dict[str, str] = {
    # Today's offenders, before Phase D moves each module onto content_indexes
    # Each entry names the task
    # that removes it; the last one empties the list, so the MR ships with no exceptions.
}


# ---------------------------------------------------------------------------
# What a family index is called
# ---------------------------------------------------------------------------

#: The v3 prefixes, from ``content_indexes.NAME_PREFIXES`` (pinned by
#: :func:`test_the_v3_prefixes_are_the_ones_content_indexes_builds`).
V3_PREFIXES: tuple[str, ...] = ("assets_", "segments_", "entities_", "vectors_")

#: A v3 physical index, alias or pattern: the prefix, a tenant (or a placeholder, or a
#: wildcard), and an optional revision or role suffix. The tenant grammar is
#: ``shared_utilities.id_utils``' (``default`` or ``tnt_`` and 16 hex digits), so a
#: counter key such as ``"vectors_deleted"`` is prose, not a name.
_V3_NAME = re.compile(
    r"^(?:assets|segments|entities|vectors)_"
    r"(?:$"  # the bare prefix, as a startswith() test uses it
    r"|(?:default|tnt_[0-9a-f]{16}|\*|\{[^{}]*\})"
    r"(?:_r\d{3}|_read|_write|_\*|\*)?$)"
)

#: Today's names for the assets and entities families, which Phase D replaces. Each is a
#: prefix. The vector plane (``entities-vectors-0001``, ``vec-osm-*``, S3 Vectors) keeps
#: its own indexes, so its names are not here:
#: the suffixes in the tree are ``-read``, ``-write``, ``-000001``, ``-template``,
#: ``-{tenant}-…`` and ``*``.
LEGACY_PREFIXES: dict[str, str] = {
    "asset-search": "assets family, asset kind (search projection)",
    "content-search": "assets family (the unified projection collections still reads)",
    "segment-search": "assets family, segment kind",
    "entity-search": "entities family, entity kind",
    "assets-0001": "assets family (pre-projection index)",
    "entities-0001": "entities family, entity kind",
    "entities-relationships-0001": "entities family, relationship kind",
    "entities-asset-links-0001": "entities family, relationship kind (asset links)",
}
_LEGACY_NAME = re.compile(
    r"^(?:" + "|".join(re.escape(prefix) for prefix in LEGACY_PREFIXES) + r")[\w\-{}.*]*$"
)

#: Modules that build family names: importing one is naming a family. Keyed by the
#: domain that owns the module, because ``infra.search_mappings`` means a different file
#: in ``templates``, ``pipelines`` and ``nodes``, and those are not families.
#:
#: Search's ``infra.content_kinds`` resolves a channel id to the tenant's read alias, so a
#: module that hands its ``read_index`` to a raw client call is naming a family.
FAMILY_NAME_MODULES: dict[str, tuple[str, ...]] = {
    "*": ("shared_utilities.content_indexes",),
    "search": ("infra.content_kinds",),
}

#: The document field that carries the kind, and the vectors family's equivalent (20.5
#: item 2). ``content_indexes.KIND_FIELD`` and ``VECTOR_FIELD`` hold the same strings.
KIND_TERM_FIELDS: tuple[str, ...] = ("document_kind", "vector_field")
KIND_FIELD_CONSTANTS: tuple[str, ...] = (
    "shared_utilities.content_indexes.KIND_FIELD",
    "shared_utilities.content_indexes.VECTOR_FIELD",
)


# ---------------------------------------------------------------------------
# What an OpenSearch call is
# ---------------------------------------------------------------------------

#: Operations that carry a query body and so need the kind term (rule b). An
#: aggregation is a ``search`` with ``aggs``, and a k-NN query is a ``search`` body.
BY_QUERY_OPS: frozenset[str] = frozenset(
    {
        "search",
        "msearch",
        "search_template",
        "count",
        "delete_by_query",
        "update_by_query",
        "reindex",
        "scroll",
        "create_pit",
    }
)
#: Writes addressed by document id, including a bulk of them. No filter is evaluated,
#: so ``assert_document_matches`` is what scopes them (20.5 items 6 and 10).
BY_ID_WRITE_OPS: frozenset[str] = frozenset({"index", "create", "update", "delete", "bulk"})
#: Reads addressed by document id. 20.5 item 7 replaces them with ``fetch_by_ids``.
BY_ID_READ_OPS: frozenset[str] = frozenset({"get", "mget", "exists"})
#: Index administration (20.2). These carry no query body, so rule (b) does not apply.
#: ``aliases`` and ``indices`` are the ``cat`` listings — the platform console's
#: vector-index listing is a ``cat.indices`` on a family pattern (23.1).
ADMIN_OPS: frozenset[str] = frozenset(
    {
        "aliases",
        "clone",
        "close",
        "delete_alias",
        "delete_index_template",
        "delete_template",
        "exists_alias",
        "flush",
        "forcemerge",
        "get_alias",
        "get_field_mapping",
        "get_index_template",
        "get_mapping",
        "get_settings",
        "get_template",
        "indices",
        "open",
        "put_alias",
        "put_index_template",
        "put_mapping",
        "put_settings",
        "put_template",
        "refresh",
        "rollover",
        "segments",
        "shards",
        "simulate_index_template",
        "stats",
        "update_aliases",
    }
)
#: Attribute chains of the client that are not the document API.
_CLIENT_NAMESPACES: frozenset[str] = frozenset(
    {"indices", "cat", "cluster", "nodes", "ingest", "snapshot", "tasks", "transport"}
)
#: Operations whose body names the index, so a body argument is an index argument.
#: ``mget`` is here as well as in :data:`BY_ID_READ_OPS`: it names one index per document
#: in its body, so a call with a body and no ``index=`` still addresses a family.
_BODY_NAMES_THE_INDEX: frozenset[str] = frozenset(
    {"bulk", "mget", "msearch", "reindex", "update_aliases"}
)

_INDEX_KEYWORDS: frozenset[str] = frozenset({"index", "name"})
_BODY_KEYWORDS: frozenset[str] = frozenset({"body", "query"})

#: The ``content_indexes`` functions that send a by-query body, with the position of
#: their ``kind`` argument. Rule (b) on a routed call is "the kind is passed".
ROUTED_BY_QUERY: dict[str, int] = {
    "search": 2,
    "count": 2,
    "fetch_by_ids": 2,
    "delete_by_query": 2,
    "update_by_query": 2,
    "reindex": 2,
}
RESOLVE_WRITE_TARGET = "shared_utilities.content_indexes.resolve_write_target"
ASSERT_DOCUMENT_MATCHES = "shared_utilities.content_indexes.assert_document_matches"


# ---------------------------------------------------------------------------
# The scanner
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One broken rule, at the line of the call that breaks it."""

    rule: str
    line: int
    operation: str
    detail: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.operation}: {self.detail}"


@functools.cache
def _parse(path: pathlib.Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


@functools.cache
def _imports(tree: ast.AST) -> dict[str, str]:
    """Local name -> what it is bound to, for every import in the module, lazy ones too.

    Cached on the tree, which :func:`_parse` already hands out one of per path, so the
    three tests that scan the real tree in one process pay for this once.
    """
    table: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                table[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    table[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    table[head] = head
    return table


def _dotted(expr: ast.expr | None) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        base = _dotted(expr.value)
        return f"{base}.{expr.attr}" if base else None
    return None


def _resolved(expr: ast.expr | None, table: dict[str, str]) -> str | None:
    """``expr``'s dotted name with its head replaced by what the imports bound it to."""
    target = _dotted(expr)
    if not target:
        return None
    head, _, rest = target.partition(".")
    if head not in table:
        return None
    return f"{table[head]}.{rest}" if rest else table[head]


@functools.cache
def _value_strings(tree: ast.Module) -> list[str]:
    """Every string in a value position, with an f-string rendered as its template.

    Bare string statements — docstrings and prose — are never evidence, so their ids are
    collected and skipped.

    ONE pass, not two. ``ast.walk`` is breadth-first, so a node that owns a ``body`` is
    always visited before the statements in it and before THEIR children: by the time
    the walk reaches a docstring's ``Constant``, the ``Expr`` statement holding it has
    already been seen through its parent's body and its id recorded. Collecting the
    ignored ids in the same pass is therefore equivalent to collecting them in a walk of
    their own, and this function runs over every one of ~1,800 modules on every scan,
    where it was the single largest cost (23 s of a 71 s scan, half of it the second
    walk). The result is read, never mutated, so caching it is safe.
    """
    ignored: set[int] = set()
    found: list[str] = []
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):  # a lambda's or an if-expression's body is an expr
            for statement in body:
                if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
                    if isinstance(statement.value.value, str):
                        ignored.add(id(statement.value))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in ignored:
                found.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            found.append(_template(node))
    return found


def _template(node: ast.JoinedStr) -> str:
    """``f"assets_{tenant}_read"`` -> ``"assets_{tenant}_read"``."""
    out = []
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            out.append(part.value)
        else:
            out.append("{}")
    return "".join(out)


@functools.cache
def names_a_family(text: str) -> bool:
    """Whether ``text`` is a family index, alias or pattern name."""
    return bool(_V3_NAME.match(text) or _LEGACY_NAME.match(text))


def _domain(relative: str) -> str:
    """``backend/src/search/infra/x.py`` -> ``search``; the shared layer -> ``*``."""
    parts = relative.split("/")
    if parts[:2] == ["backend", "src"] and len(parts) > 3:
        return parts[2]
    return "*"


def _family_name_modules(relative: str) -> tuple[str, ...]:
    return FAMILY_NAME_MODULES["*"] + FAMILY_NAME_MODULES.get(_domain(relative), ())


def _module_names_a_family(tree: ast.Module, relative: str, table: dict[str, str]) -> bool:
    if any(names_a_family(text) for text in _value_strings(tree)):
        return True
    modules = _family_name_modules(relative)
    return any(
        bound.startswith(f"{module}.") or bound == module
        for bound in table.values()
        for module in modules
    )


def _receiver_segments(expr: ast.expr) -> list[str]:
    """``get_client().indices`` -> ``["get_client", "indices"]``.

    A call in the chain contributes its own name, so a client built on the spot reads
    the same as one held in a variable.
    """
    segments: list[str] = []
    node: ast.expr | None = expr
    while node is not None:
        if isinstance(node, ast.Attribute):
            segments.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Name):
            segments.append(node.id)
            break
        elif isinstance(node, ast.Call):
            called = _dotted(node.func)
            if called:
                segments.extend(reversed(called.split(".")))
            break
        elif isinstance(node, ast.Subscript):
            node = node.value
        else:
            break
    segments.reverse()
    return segments


def _is_client_receiver(expr: ast.expr) -> bool:
    """Whether ``expr`` looks like an OpenSearch client or one of its namespaces."""
    segments = _receiver_segments(expr)
    if not segments:
        return False
    if segments[-1] in _CLIENT_NAMESPACES:
        return True
    return any("client" in part.lower() or "opensearch" in part.lower() for part in segments)


def _keywords(call: ast.Call) -> dict[str, ast.expr]:
    return {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}


def _names_an_index(call: ast.Call, operation: str) -> bool:
    """Whether the call addresses an index, rather than the cluster or a scroll id."""
    keywords = _keywords(call)
    if _INDEX_KEYWORDS & keywords.keys():
        return True
    if operation in BY_QUERY_OPS or operation in _BODY_NAMES_THE_INDEX:
        # A by-query call with a body and no index searches every index, families
        # included; bulk, msearch and _reindex name their indexes inside the body.
        return bool(_BODY_KEYWORDS & keywords.keys()) or bool(call.args)
    if operation in BY_ID_READ_OPS:
        # A by-id read takes its index POSITIONALLY as often as by keyword
        # (``client.get("assets_t_read", doc_id)``), and ``mget`` names one index per
        # document inside its body (``{"docs": [{"_index": ..., "_id": ...}]}``). Before
        # this, neither shape was index evidence at all, so a family-named by-id read
        # escaped rule (a) entirely — the one rule that does apply to them (20.5 item 7).
        return bool(call.args) or bool(_BODY_KEYWORDS & keywords.keys())
    return False


def _operation(call: ast.Call) -> tuple[str, str] | None:
    """``(class, name)`` for an OpenSearch operation; ``None`` for anything else.

    The class is ``by_query``, ``by_id_write``, ``by_id_read`` or ``admin``. A
    ``create``, ``delete``, ``get`` or ``exists`` on a client namespace such as
    ``.indices`` is administration, not a document operation.
    """
    if not isinstance(call.func, ast.Attribute):
        return None
    name = call.func.attr
    segments = _receiver_segments(call.func.value)
    on_namespace = bool(segments) and segments[-1] in _CLIENT_NAMESPACES
    if on_namespace and (name in ADMIN_OPS or name in BY_ID_READ_OPS or name in BY_ID_WRITE_OPS):
        return ("admin", name)
    if name in BY_QUERY_OPS:
        return ("by_query", name)
    if name in BY_ID_WRITE_OPS:
        return ("by_id_write", name)
    if name in BY_ID_READ_OPS:
        return ("by_id_read", name)
    if name in ADMIN_OPS:
        return ("admin", name)
    return None


def _is_by_query(call: ast.Call) -> bool:
    operation = _operation(call)
    return operation is not None and operation[0] == "by_query"


def _routed(call: ast.Call, table: dict[str, str]) -> str | None:
    """The sanctioned function this call resolves to, or ``None`` for a raw call."""
    resolved = _resolved(call.func, table)
    if resolved and any(
        resolved == module or resolved.startswith(f"{module}.") for module in SANCTIONED_MODULES
    ):
        return resolved
    return None


def _calls(tree: ast.Module, table: dict[str, str]) -> set[str]:
    """Every called name resolved through the imports, for module-level evidence."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            resolved = _resolved(node.func, table)
            if resolved:
                found.add(resolved)
    return found


def _mentions_kind_field(node: ast.AST, table: dict[str, str]) -> bool:
    """Whether ``node`` names ``document_kind`` or ``vector_field``, however spelled."""
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and child.value in KIND_TERM_FIELDS:
            return True
        if isinstance(child, (ast.Name, ast.Attribute)):
            resolved = _resolved(child, table)
            if resolved in KIND_FIELD_CONSTANTS:
                return True
    return False


def _knn_bodies(tree: ast.Module) -> Iterator[tuple[int, ast.expr]]:
    """Every ``{"knn": …}`` dict literal, with the line it starts on."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == "knn":
                yield (node.lineno, value)


def _enclosing(tree: ast.Module) -> dict[int, ast.AST]:
    """Call node id -> the function that holds it, for the body-level kind-term check."""
    owners: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    owners.setdefault(id(child), node)
    return owners


def _assignments(tree: ast.Module) -> dict[str, list[ast.expr]]:
    """Name -> the values bound to it anywhere in the module, module level or not.

    A ``for`` target is bound to what it iterates, because ``for index in
    (RELATIONSHIPS_INDEX, ASSET_LINKS_INDEX)`` names both indexes it then writes.
    """
    bound: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = list(node.targets), node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [node.target], node.value
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            targets, value = [node.target], node.iter
        if value is None:
            continue
        for target in targets:
            for name in ast.walk(target):
                if isinstance(name, ast.Name):
                    bound.setdefault(name.id, []).append(value)
    return bound


def _functions(tree: ast.Module) -> dict[str, ast.AST]:
    """Name -> definition, for every function in the module, nested ones too."""
    defined: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.setdefault(node.name, node)
    return defined


@dataclass(frozen=True)
class _Context:
    """One module, parsed once: what it imports, assigns, calls and names."""

    path: pathlib.Path
    relative: str
    tree: ast.Module
    table: dict[str, str]
    bound: dict[str, list[ast.expr]]
    functions: dict[str, ast.AST]
    owners: dict[int, ast.AST]
    name_modules: tuple[str, ...]
    resolves_target: bool
    asserts_document: bool
    kind_in_module: bool
    #: Memo of :func:`_name_names_a_family`: a name is followed once per module, not
    #: once per call argument, which is what keeps the scan a few seconds.
    named: dict[str, bool]
    #: The names being followed right now, so a cycle of names ends.
    active: set[str]
    #: How many times a cycle has been cut, so a result reached through one is used
    #: but not remembered: a cut can only hide evidence, never invent it.
    cuts: list[int]


@functools.cache
def _context(path: pathlib.Path, relative: str) -> _Context:
    tree = _parse(path)
    table = _imports(tree)
    called = _calls(tree, table)
    return _Context(
        path=path,
        relative=relative,
        tree=tree,
        table=table,
        bound=_assignments(tree),
        functions=_functions(tree),
        owners=_enclosing(tree),
        name_modules=_family_name_modules(relative),
        resolves_target=RESOLVE_WRITE_TARGET in called,
        asserts_document=ASSERT_DOCUMENT_MATCHES in called,
        kind_in_module=_mentions_kind_field(tree, table),
        named={},
        active=set(),
        cuts=[0],
    )


def _from_a_family_name_module(expr: ast.expr, context: _Context) -> bool:
    """Whether ``expr`` reads a name a family-name module exported (``read_alias`` …)."""
    resolved = _resolved(expr, context.table)
    if not resolved:
        return False
    return any(
        resolved == module or resolved.startswith(f"{module}.") for module in context.name_modules
    )


def _expr_names_a_family(expr: ast.AST, context: _Context) -> bool:
    """Whether ``expr``, followed through what it reads, names a family index.

    Followed one name at a time through the module's assignments and its own functions,
    which is what makes each of these evidence:

    * ``index=f"assets_{tenant}_read"`` — the name itself;
    * ``INDEX_NAME = os.environ.get("INDEX_NAME", "asset-search-write")`` and then
      ``index=INDEX_NAME`` — the environment default is the name;
    * ``index=_entities_index_name(tenant)`` — a helper that returns the constant;
    * ``index=target.index`` where ``target = resolve_write_target(…)``, and
      ``index=tenant_read_alias(projection, tenant)`` — a name built by a module whose
      job is building family names (:data:`FAMILY_NAME_MODULES`).

    An index the guard cannot read statically — an operator's request parameter on the
    platform console's query route, a vector route target out of a DynamoDB record —
    names no family here, and the call is not this guard's to judge.
    """
    reads: set[str] = set()
    for node in ast.walk(expr):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if names_a_family(node.value):
                return True
        elif isinstance(node, ast.JoinedStr):
            if names_a_family(_template(node)):
                return True
        elif isinstance(node, (ast.Name, ast.Attribute)):
            if _from_a_family_name_module(node, context):
                return True
            if isinstance(node, ast.Name):
                reads.add(node.id)
    return any(_name_names_a_family(name, context) for name in reads)


def _name_names_a_family(name: str, context: _Context) -> bool:
    """Whether what ``name`` is bound to, or the function of that name, names a family."""
    if name in context.named:
        return context.named[name]
    if name in context.active:
        context.cuts[0] += 1  # a cycle: this answer is not remembered
        return False
    context.active.add(name)
    cuts = context.cuts[0]
    try:
        found = any(_expr_names_a_family(value, context) for value in context.bound.get(name, []))
        function = context.functions.get(name)
        if not found and function is not None:
            found = any(
                _expr_names_a_family(statement, context)
                for statement in getattr(function, "body", [])
            )
    finally:
        context.active.discard(name)
    if found or context.cuts[0] == cuts:
        context.named[name] = found
    return found


def _call_names_a_family(
    call: ast.Call, context: _Context, operation: str, *, given: frozenset[str] = frozenset()
) -> bool:
    """Whether this call's own arguments name a family index.

    ``bulk``, ``msearch``, ``_reindex`` and ``_aliases`` name their indexes inside the
    body, which is usually appended to rather than assigned, so for those the evidence
    is the function that builds the body. ``given`` holds parameter names a calling
    module filled with a family name.
    """
    arguments: list[ast.AST] = [*call.args, *_keywords(call).values()]
    if operation in _BODY_NAMES_THE_INDEX:
        arguments.append(context.owners.get(id(call), context.tree))
    if given and any(
        isinstance(node, ast.Name) and node.id in given
        for argument in _index_arguments(call, operation, context)
        for node in ast.walk(argument)
    ):
        return True
    return any(_expr_names_a_family(argument, context) for argument in arguments)


def _index_arguments(call: ast.Call, operation: str, context: _Context) -> list[ast.AST]:
    """The arguments that choose the index: what a caller hands over is only this.

    A document a caller built does not make the callee's own index a family index —
    ``record_telemetry(document=…)`` writes the search-telemetry index whatever the
    document says — so a handed-over family name counts only where the index is named.
    """
    keywords = _keywords(call)
    named = [keywords[keyword] for keyword in _INDEX_KEYWORDS if keyword in keywords]
    if named:
        return list(named)
    if operation in _BODY_NAMES_THE_INDEX:
        body = [keywords[keyword] for keyword in _BODY_KEYWORDS if keyword in keywords]
        return [*body, *call.args, context.owners.get(id(call), context.tree)]
    return list(call.args)


#: How each operation class reads in a finding.
_OPERATION_PROSE = {
    "by_query": "a by-query call",
    "by_id_read": "a fetch by id",
    "admin": "an index-administration call",
}


def _call_findings(
    call: ast.Call,
    context: _Context,
    *,
    line: int,
    via: str = "",
    given: frozenset[str] = frozenset(),
) -> list[Finding]:
    """The rules one OpenSearch call breaks, as seen from the module it is attributed to.

    ``via`` names the same-domain helper a delegated call sits in, so the finding reads
    at the module that handed it the family name, and ``given`` holds that helper's
    parameters the caller filled with a family name — the helper's own index argument is
    then evidence even though the name is not written in its file.
    """
    operation = _operation(call)
    if operation is None or not isinstance(call.func, ast.Attribute):
        return []
    kind, name = operation
    if not _is_client_receiver(call.func.value) or not _names_an_index(call, name):
        return []
    if not _call_names_a_family(call, context, name, given=given):
        return []
    where = f" (through {via})" if via else ""

    if kind == "by_id_write":
        # The one sanctioned raw call: the target comes from resolve_write_target and
        # the document passes assert_document_matches (20.5 items 1 and 6).
        found = []
        if not context.resolves_target:
            found.append(
                Finding(
                    RULE_ONE_PATH,
                    line,
                    name,
                    f"writes a family index with a target content_indexes did not resolve{where}",
                )
            )
        if not context.asserts_document:
            found.append(
                Finding(
                    RULE_KIND_TERM,
                    line,
                    name,
                    f"writes a family document by id without assert_document_matches{where}",
                )
            )
        return found

    found = [
        Finding(
            RULE_ONE_PATH,
            line,
            name,
            f"{_OPERATION_PROSE[kind]} on a family index outside content_indexes{where}",
        )
    ]
    if kind == "by_query":
        owner = context.owners.get(id(call), context.tree)
        if not _mentions_kind_field(owner, context.table) and not context.kind_in_module:
            found.append(
                Finding(
                    RULE_KIND_TERM,
                    line,
                    name,
                    f"sends a by-query body that names no document_kind or vector_field{where}",
                )
            )
    return found


#: The flat packages a domain's Lambda imports its own code from, relative to the domain.
_DOMAIN_PACKAGES = {"domain": "domain", "infra": "infra", "routes": "api/routes"}


def _delegate(
    path: pathlib.Path, relative: str, qualified: str
) -> tuple[pathlib.Path, str, ast.AST] | None:
    """The same-domain function ``qualified`` names (``domain.rule_matching.match``)."""
    package, _, rest = qualified.partition(".")
    module, _, function = rest.rpartition(".")
    if package not in _DOMAIN_PACKAGES or not module or not function:
        return None
    parts = relative.split("/")
    if parts[:2] != ["backend", "src"] or len(parts) < 4:
        return None  # the shared layer has no domain packages to delegate within
    # The domain root on disk, found by walking up as far as the relative path says.
    root = path.parents[len(parts) - 4]
    inside = root / _DOMAIN_PACKAGES[package] / f"{module.replace('.', '/')}.py"
    if not inside.is_file():
        return None
    for node in _parse(inside).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function:
            prefix = "/".join(parts[:3])
            return (inside, f"{prefix}/{inside.relative_to(root).as_posix()}", node)
    return None


def _family_parameters(call: ast.Call, function: ast.AST, context: _Context) -> frozenset[str]:
    """The delegate's parameters this call fills with a family name."""
    arguments = getattr(function, "args", None)
    if arguments is None:
        return frozenset()
    positional = [argument.arg for argument in [*arguments.posonlyargs, *arguments.args]]
    bound: dict[str, ast.expr] = dict(zip(positional, call.args, strict=False))
    bound.update(_keywords(call))
    return frozenset(name for name, value in bound.items() if _expr_names_a_family(value, context))


def module_findings(path: pathlib.Path, relative: str) -> list[Finding]:
    """Every rule one module breaks; empty for a module that breaks none."""
    tree = _parse(path)
    # The cheap test first: most of the tree never mentions a family at all.
    if not _module_names_a_family(tree, relative, _imports(tree)):
        return []
    context = _context(path, relative)

    findings: list[Finding] = []
    raw_by_query = False
    for call in (node for node in ast.walk(context.tree) if isinstance(node, ast.Call)):
        routed = _routed(call, context.table)
        if routed:
            function = routed.rpartition(".")[2]
            position = ROUTED_BY_QUERY.get(function)
            if position is not None and not _passes_a_kind(call, position):
                findings.append(
                    Finding(
                        RULE_KIND_TERM,
                        call.lineno,
                        f"content_indexes.{function}",
                        "sends a by-query body through content_indexes without a kind",
                    )
                )
            continue

        broken = _call_findings(call, context, line=call.lineno)
        if broken:
            findings.extend(broken)
            raw_by_query |= _is_by_query(call)
            continue

        # A call that hands a family name to a same-domain helper: the helper's own
        # OpenSearch calls belong to the module that chose the index (one level deep,
        # as test_governed_writes follows a delegated write).
        resolved = _resolved(call.func, context.table)
        if not resolved or not any(
            _expr_names_a_family(argument, context)
            for argument in [*call.args, *_keywords(call).values()]
        ):
            continue
        delegate = _delegate(path, relative, resolved)
        if delegate is None:
            continue
        delegate_path, delegate_relative, function_node = delegate
        inner = _context(delegate_path, delegate_relative)
        given = _family_parameters(call, function_node, context)
        for node in ast.walk(function_node):
            if not isinstance(node, ast.Call) or _routed(node, inner.table):
                continue
            broken = _call_findings(node, inner, line=call.lineno, via=resolved, given=given)
            if broken:
                findings.extend(broken)
                raw_by_query |= _is_by_query(node)

    if raw_by_query:
        # A k-NN body this module sends itself: the term goes inside knn.filter, never
        # in an outer bool (20.5 item 4). A body sent through content_indexes gets its
        # clauses put there by scoped_body, so those are not checked here.
        for line, body in _knn_bodies(context.tree):
            if not _mentions_kind_field(body, context.table):
                findings.append(
                    Finding(
                        RULE_KIND_TERM,
                        line,
                        "knn",
                        "a k-NN body whose knn.filter carries no kind term",
                    )
                )
    return sorted(set(findings), key=lambda found: (found.line, found.rule, found.detail))


def _passes_a_kind(call: ast.Call, position: int) -> bool:
    """Whether a ``content_indexes`` by-query call is given a kind at all."""
    keywords = _keywords(call)
    if "kind" in keywords:
        return not _is_none(keywords["kind"])
    if len(call.args) > position:
        return not _is_none(call.args[position])
    return False


def _is_none(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is None


@functools.cache
def _findings(trees: tuple[tuple[str, str], ...]) -> dict[str, list[Finding]]:
    """:func:`findings`, memoized per tree set: four tests read the same real tree."""
    found: dict[str, list[Finding]] = {}
    for root, prefix in trees:
        base = pathlib.Path(root)
        for path in _source_files(root):
            relative = f"{prefix}/{path.relative_to(base).as_posix()}"
            if relative == THE_ONE_PATH or "/tests/" in relative:
                continue
            broken = module_findings(path, relative)
            if broken:
                found[relative] = broken
    return found


def findings(trees: Sequence[tuple[str, str]]) -> dict[str, list[Finding]]:
    """Every module under ``trees`` that breaks a rule, keyed by its prefixed path.

    Parsing and the result are both memoized by path, so a caller must not write a
    module into a tree it has already scanned and expect the scan to notice.
    """
    return _findings(tuple(trees))


def scan(trees: Sequence[tuple[str, str]]) -> dict[str, set[str]]:
    """Path -> the rules it breaks, the shape the allowlist is written against."""
    return {path: {found.rule for found in broken} for path, broken in findings(trees).items()}


def _repo_trees() -> tuple[tuple[str, str], ...]:
    return tuple((str(REPO_ROOT / root), prefix) for root, prefix in TREES)


def _report(found: dict[str, list[Finding]]) -> str:
    return "\n".join(
        f"  {path}\n" + "\n".join(f"    {finding}" for finding in broken)
        for path, broken in sorted(found.items())
    )


# ---------------------------------------------------------------------------
# The guard over the real tree
# ---------------------------------------------------------------------------


def test_every_family_named_opensearch_call_goes_through_content_indexes():
    unlisted = {
        path: [found for found in broken if found.rule == RULE_ONE_PATH]
        for path, broken in findings(_repo_trees()).items()
        if path not in ALLOWLIST
    }
    unlisted = {path: broken for path, broken in unlisted.items() if broken}
    assert not unlisted, (
        "These modules call OpenSearch on a content-index family outside "
        "shared_utilities.content_indexes (design.md 20.5 item 10, rule a). Reads go "
        "through content_indexes.search/count/fetch_by_ids, by-query operations through "
        "its delete_by_query/update_by_query/reindex, writes through resolve_write_target, "
        "and administration through its admin helpers:\n" + _report(unlisted)
    )


def test_every_by_query_body_carries_its_kind_term():
    unlisted = {
        path: [found for found in broken if found.rule == RULE_KIND_TERM]
        for path, broken in findings(_repo_trees()).items()
        if path not in ALLOWLIST
    }
    unlisted = {path: broken for path, broken in unlisted.items() if broken}
    assert not unlisted, (
        "These modules send a by-query body to a content-index family without its "
        "document_kind (or vector_field) term, or write a family document by id without "
        "assert_document_matches (design.md 20.5 item 10, rule b). An alias filter does "
        "not scope a by-id write at all, and nothing may rely on an alias filter for a "
        "by-query one (item 5):\n" + _report(unlisted)
    )


def test_the_allowlist_only_shrinks():
    current = scan(_repo_trees())
    stale = sorted(path for path in ALLOWLIST if path not in current)
    assert not stale, (
        "These allowlisted modules no longer break a rule (or no longer exist). Remove "
        "them from ALLOWLIST; the list may only shrink (tasks.md section 1), and U8 "
        "empties and deletes it:\n" + "\n".join(f"  {path}" for path in stale)
    )


def test_both_trees_are_really_read():
    """A guard that scans nothing passes everything; check the trees before trusting it.

    Deliberately not "the scan finds offenders": it must not find any once U8 has
    converted the last one. What must stay true is that the trees are there, that
    modules in them still name families, and that the scanner still sees the calls
    going through ``content_indexes`` — the number of those only grows.
    """
    family_named = 0
    routed = 0
    for root, prefix in _repo_trees():
        base = pathlib.Path(root)
        assert base.is_dir(), f"{prefix} is not a directory; the guard scans nothing"
        files = list(_source_files(root))
        assert len(files) > 20, f"{prefix} has {len(files)} files; the tree looks wrong"
        for path in files:
            tree = _parse(path)
            table = _imports(tree)
            relative = f"{prefix}/{path.relative_to(base).as_posix()}"
            if not _module_names_a_family(tree, relative, table):
                continue
            family_named += 1
            routed += sum(
                1 for node in ast.walk(tree) if isinstance(node, ast.Call) and _routed(node, table)
            )
    assert family_named > 1, "no module in either tree names a family; the matcher is broken"
    assert routed > 1, "no call goes through content_indexes; the resolver is broken"
    assert (REPO_ROOT / THE_ONE_PATH).is_file()


def test_every_allowlist_entry_is_a_file_and_names_the_unit_that_removes_it():
    """A renamed or deleted entry is not an exception to anything; it is a stale list."""
    missing = sorted(path for path in ALLOWLIST if not (REPO_ROOT / path).is_file())
    assert not missing, f"These allowlisted files no longer exist: {missing}"
    unattributed = sorted(
        path
        for path, reason in ALLOWLIST.items()
        if not re.match(r"^D-(assets|entities|search|collections): \S", reason)
    )
    assert not unattributed, (
        "Each entry says which Phase D task removes it (D-assets, D-entities, D-search, "
        f"D-collections); the last one empties the list: {unattributed}"
    )


def test_the_one_path_exists_and_is_the_module_the_rules_name():
    """The guard is vacuous if ``content_indexes`` is not where it says it is."""
    path = REPO_ROOT / THE_ONE_PATH
    assert path.is_file(), f"{THE_ONE_PATH} is the one path to the families; it is missing"
    exported = _exported_names(path)
    required = (
        set(ROUTED_BY_QUERY)
        | {"resolve_write_target", "assert_document_matches"}
        | {"create_index", "put_mapping", "get_mapping", "put_settings", "move_aliases"}
    )
    missing = sorted(required - exported)
    assert not missing, f"content_indexes no longer exports {missing}; update the guard"


def test_the_v3_prefixes_are_the_ones_content_indexes_builds():
    """``NAME_PREFIXES`` is the family-name authority; the guard must not drift from it."""
    prefixes = _literal_tuple(REPO_ROOT / THE_ONE_PATH, "NAME_PREFIXES")
    assert set(prefixes) == set(V3_PREFIXES), (
        f"content_indexes.NAME_PREFIXES is {prefixes}; V3_PREFIXES is {V3_PREFIXES}"
    )
    for prefix in prefixes:
        assert names_a_family(f"{prefix}default_read")
        assert names_a_family(f"{prefix}tnt_0123456789abcdef_r001")
        assert names_a_family(f"{prefix}*")


def test_the_kind_term_fields_are_the_ones_content_indexes_adds():
    """Rule (b) looks for the field names ``system_clauses`` puts in every body."""
    path = REPO_ROOT / THE_ONE_PATH
    declared = (_literal_string(path, "KIND_FIELD"), _literal_string(path, "VECTOR_FIELD"))
    assert set(declared) == set(KIND_TERM_FIELDS), (
        f"content_indexes names the kind term {declared}; the guard looks for {KIND_TERM_FIELDS}"
    )


def _literal_string(path: pathlib.Path, name: str) -> str:
    """The literal string assigned to ``name`` at the top level of ``path``."""
    for node in _parse(path).body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return node.value.value
    raise AssertionError(f"{path.name} no longer assigns a string to {name}; update the guard")


def test_a_counter_key_that_starts_with_a_prefix_is_not_a_family_name():
    """The prefixes are also English words; only a name-shaped string is evidence."""
    for prose in ("vectors_deleted", "assets_found", "entities_examined", "assets_refreshed"):
        assert not names_a_family(prose)
    for shared in ("collections-0001", "models-0001", "audit-logs-000001"):
        assert not names_a_family(shared), "a shared index of 20.1 is not a family"


def _exported_names(path: pathlib.Path) -> set[str]:
    return set(_literal_tuple(path, "__all__"))


def _literal_tuple(path: pathlib.Path, name: str) -> tuple[str, ...]:
    """The literal strings assigned to ``name`` at the top level of ``path``."""
    for node in _parse(path).body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            value = node.value
            if isinstance(value, (ast.Tuple, ast.List)):
                return tuple(
                    element.value
                    for element in value.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                )
    raise AssertionError(f"{path.name} no longer assigns {name}; update the guard")


# ---------------------------------------------------------------------------
# The guard over fixtures: it must fail, and must not fail vacuously
# ---------------------------------------------------------------------------

_INDEXERS = "backend/src/assets/workers/index_assets"


@pytest.fixture
def tree(tmp_path: pathlib.Path):
    """Write modules into a throwaway tree and scan it with the real scanner."""
    trees = tuple((str(tmp_path / root), prefix) for root, prefix in TREES)

    def write(relative: str, source: str) -> pathlib.Path:
        for root, prefix in TREES:
            if relative.startswith(f"{prefix}/"):
                path = tmp_path / root / relative[len(prefix) + 1 :]
                break
        else:
            raise AssertionError(f"{relative} is outside the scanned trees")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path

    write.trees = trees  # type: ignore[attr-defined]
    return write


def test_a_raw_search_on_a_family_breaks_both_rules(tree):
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        from opensearch_client import get_client

        INDEX = "asset-search-read"

        def run(body):
            return get_client().search(index=INDEX, body=body)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/search/infra/search_gateway.py": {RULE_ONE_PATH, RULE_KIND_TERM}
    }


def test_a_raw_search_that_names_its_kind_breaks_only_rule_a(tree):
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        from opensearch_client import get_client

        def run(tenant):
            body = {"query": {"bool": {"filter": [
                {"term": {"tenant_id": tenant}},
                {"term": {"document_kind": "asset"}},
            ]}}}
            return get_client().search(index=f"assets_{tenant}_read", body=body)
        """,
    )
    assert scan(tree.trees) == {"backend/src/search/infra/search_gateway.py": {RULE_ONE_PATH}}


def test_a_read_through_content_indexes_passes(tree):
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        from shared_utilities import content_indexes
        from shared_utilities.content_indexes import DocumentKind

        def run(client, tenant, body):
            return content_indexes.search(
                client, "assets", DocumentKind.ASSET, tenant=tenant, body=body, lifecycle=True
            )
        """,
    )
    assert scan(tree.trees) == {}


def test_a_read_through_content_indexes_without_a_kind_breaks_rule_b(tree):
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        from shared_utilities.content_indexes import search

        def run(client, tenant, body):
            return search(client, "assets", None, tenant=tenant, body=body, lifecycle=True)
        """,
    )
    assert scan(tree.trees) == {"backend/src/search/infra/search_gateway.py": {RULE_KIND_TERM}}


def test_a_by_query_operation_through_content_indexes_passes_with_its_kind(tree):
    """The kind may be a keyword, and the clauses are then content_indexes' to add."""
    tree(
        "backend/src/assets/workers/index_segments/search_gateway.py",
        """
        from shared_utilities import content_indexes
        from shared_utilities.content_indexes import DocumentKind

        def purge(client, tenant, asset_id):
            body = {"query": {"term": {"asset_id": asset_id}}}
            content_indexes.delete_by_query(
                client, "assets", kind=DocumentKind.SEGMENT, tenant=tenant, body=body
            )
            content_indexes.reindex(
                client, "assets", DocumentKind.ASSET, tenant=tenant, from_revision=1, to_revision=2
            )
        """,
    )
    assert scan(tree.trees) == {}


def test_a_knn_body_sent_through_content_indexes_is_not_checked_here(tree):
    """``scoped_body`` puts the clauses inside every ``knn.filter`` (20.5 item 4).

    Its own tests prove that. A caller that passes a k-NN body to ``content_indexes``
    therefore does not repeat the term, and the k-NN check must not ask it to.
    """
    tree(
        "backend/src/entities/api/routes/search_entities_semantic.py",
        """
        from shared_utilities import content_indexes
        from shared_utilities.content_indexes import DocumentKind

        def run(client, tenant, embedding, k):
            body = {"query": {"knn": {"embedding_vector": {"vector": embedding, "k": k}}}}
            return content_indexes.search(
                client,
                "entities",
                DocumentKind.ENTITY_EMBEDDING,
                tenant=tenant,
                body=body,
                lifecycle=False,
            )
        """,
    )
    assert scan(tree.trees) == {}


def test_an_admin_call_outside_the_helpers_breaks_rule_a(tree):
    tree(
        "backend/src/assets/workers/reconcile_index/handler.py",
        """
        from opensearch_client import get_client

        def ensure(tenant, body):
            get_client().indices.create(index=f"assets_{tenant}_r001", body=body)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/assets/workers/reconcile_index/handler.py": {RULE_ONE_PATH}
    }


def test_an_admin_call_through_the_helpers_passes(tree):
    tree(
        "backend/src/assets/workers/reconcile_index/handler.py",
        """
        from shared_utilities import content_indexes, tenant_index
        from infra.index_mapping import index_body

        def ensure(client, tenant):
            tenant_index.ensure_index(client, "assets", tenant, index_body())
            content_indexes.put_mapping(client, "assets", tenant, {"properties": {}})
        """,
    )
    assert scan(tree.trees) == {}


def test_a_cluster_level_call_names_no_index_and_is_not_a_finding(tree):
    """``tenant_index``'s capacity reading (22.2) is the real shape of this case."""
    tree(
        f"{SHARED_UTILITIES}/tenant_index.py",
        """
        from shared_utilities import content_indexes

        def read_capacity(client):
            return (
                client.cluster.get_settings(include_defaults=True, flat_settings=True),
                client.nodes.stats(metric="jvm"),
                client.cat.shards(format="json", h="state"),
            )
        """,
    )
    assert scan(tree.trees) == {}


def test_an_mget_that_names_a_family_only_in_its_body_is_seen(tree):
    """``mget`` names one index PER DOCUMENT, so a body-only call still names a family.

    The guard had no fixture for any by-id-read shape, and both of these escaped it:
    rule (a) is the one rule that applies to a by-id read (20.5 item 7), so a
    family-named ``mget`` or ``get`` outside ``content_indexes`` was invisible.
    """
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        def read(client, tenant, ids):
            return client.mget(
                body={"docs": [{"_index": f"assets_{tenant}_read", "_id": i} for i in ids]}
            )
        """,
    )
    assert scan(tree.trees) == {f"{_INDEXERS}/search_gateway.py": {RULE_ONE_PATH}}


def test_a_by_id_read_whose_index_is_positional_is_seen(tree):
    """``client.get("assets_t_read", doc_id)`` names an index as surely as ``index=``."""
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        def read(client, tenant, doc_id):
            return client.get(f"assets_{tenant}_read", doc_id)
        """,
    )
    assert scan(tree.trees) == {f"{_INDEXERS}/search_gateway.py": {RULE_ONE_PATH}}


def test_a_by_id_read_through_content_indexes_passes(tree):
    """``fetch_by_ids`` is the sanctioned replacement (20.5 item 7), and it routes."""
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        from shared_utilities.content_indexes import DocumentKind, fetch_by_ids

        def read(client, tenant, ids):
            return fetch_by_ids(client, "assets", tenant, DocumentKind.ASSET, ids)
        """,
    )
    assert scan(tree.trees) == {}


def test_a_cluster_level_by_id_read_is_not_a_finding(tree):
    """A by-id read with neither an index nor a body addresses no family."""
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        def ping(client):
            return client.exists()
        """,
    )
    assert scan(tree.trees) == {}


def test_a_by_id_write_with_a_resolved_target_and_the_assert_passes(tree):
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        from shared_utilities.content_indexes import (
            DocumentKind,
            assert_document_matches,
            resolve_write_target,
        )

        def write(client, tenant, doc):
            target = resolve_write_target("assets", tenant, DocumentKind.ASSET)
            assert_document_matches(target, doc)
            client.index(index=target.index, id=doc["asset_id"], body=doc)
        """,
    )
    assert scan(tree.trees) == {}


def test_a_by_id_write_without_the_assert_breaks_rule_b(tree):
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        from shared_utilities.content_indexes import DocumentKind, resolve_write_target

        def write(client, tenant, doc):
            target = resolve_write_target("assets", tenant, DocumentKind.ASSET)
            client.index(index=target.index, id=doc["asset_id"], body=doc)
        """,
    )
    assert scan(tree.trees) == {f"{_INDEXERS}/search_gateway.py": {RULE_KIND_TERM}}


def test_a_by_id_write_on_a_name_of_its_own_breaks_both_rules(tree):
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        import os

        from opensearch_client import get_client

        INDEX_NAME = os.environ.get("INDEX_NAME", "asset-search-write")

        def write(doc, doc_id):
            get_client().index(index=INDEX_NAME, id=doc_id, body=doc)
        """,
    )
    assert scan(tree.trees) == {f"{_INDEXERS}/search_gateway.py": {RULE_ONE_PATH, RULE_KIND_TERM}}


def test_a_bulk_of_by_id_writes_is_a_by_id_write(tree):
    tree(
        "backend/src/assets/workers/index_segments/search_gateway.py",
        """
        from opensearch_client import get_client

        INDEX_NAME = "segment-search-write"

        def write(rows):
            body = []
            for row in rows:
                body.append({"index": {"_index": INDEX_NAME, "_id": row["id"]}})
                body.append(row)
            get_client().bulk(body=body, refresh=False)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/assets/workers/index_segments/search_gateway.py": {
            RULE_ONE_PATH,
            RULE_KIND_TERM,
        }
    }


def test_a_knn_body_whose_filter_has_no_kind_term_breaks_rule_b(tree):
    tree(
        "backend/src/entities/infra/entity_vector_gateway.py",
        """
        import os

        from opensearch_client import get_client

        _INDEX = os.environ.get("ENTITY_SEARCH_INDEX", "entity-search-read")

        def query(embedding, tenant_id, k):
            body = {
                "size": k,
                "query": {
                    "knn": {
                        "embedding": {
                            "vector": list(embedding),
                            "k": k,
                            "filter": {"term": {"tenant_id": tenant_id}},
                        }
                    }
                },
            }
            return get_client().search(index=_INDEX, body=body)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/entities/infra/entity_vector_gateway.py": {RULE_ONE_PATH, RULE_KIND_TERM}
    }


def test_a_knn_body_with_the_term_inside_the_filter_breaks_only_rule_a(tree):
    tree(
        "backend/src/entities/infra/entity_vector_gateway.py",
        """
        from opensearch_client import get_client

        def query(embedding, tenant_id, k):
            body = {
                "query": {
                    "knn": {
                        "embedding_vector": {
                            "vector": list(embedding),
                            "k": k,
                            "filter": {"bool": {"filter": [
                                {"term": {"tenant_id": tenant_id}},
                                {"term": {"document_kind": "entity_embedding"}},
                            ]}},
                        }
                    }
                },
            }
            return get_client().search(index=f"entities_{tenant_id}_read", body=body)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/entities/infra/entity_vector_gateway.py": {RULE_ONE_PATH}
    }


def test_a_module_that_names_no_family_is_not_scanned(tree):
    """Every other OpenSearch plane keeps its own gateway; this guard is not about them."""
    tree(
        "backend/src/audit/infra/search_gateway.py",
        """
        from opensearch_client import get_client

        INDEX = "audit-logs-write"

        def run(body):
            return get_client().search(index=INDEX, body=body)
        """,
    )
    tree(
        "backend/src/collections/api/dependencies.py",
        """
        import os

        from opensearch_client import get_client

        def run(body):
            index = os.environ.get("OPENSEARCH_COLLECTION_INDEX", "collections-0001")
            return get_client().search(index=index, body=body)
        """,
    )
    assert scan(tree.trees) == {}


def test_prose_about_a_family_is_not_naming_one(tree):
    """A docstring that mentions an index is not a call that names one."""
    tree(
        "backend/src/search/domain/query_builder.py",
        '''
        """A blended search reads ``asset-search`` and ``segment-search`` together."""

        from opensearch_client import get_client

        def run(index, body):
            """Reads ``asset-search-read``."""
            return get_client().search(index=index, body=body)
        ''',
    )
    assert scan(tree.trees) == {}


def test_a_body_built_from_a_family_name_module_is_naming_a_family(tree):
    """A gateway that names no index literally: it gets the name from search's builder."""
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        from infra.content_kinds import read_index

        ASSET_READ_ALIAS = read_index("asset-search", "default")

        def query(client, vector, k, tenant_id):
            body = {
                "size": k,
                "query": {"knn": {"embedding": {
                    "vector": list(vector),
                    "k": k,
                    "filter": {"term": {"tenant_id": tenant_id}},
                }}},
            }
            return client.search(index=ASSET_READ_ALIAS, body=body)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/search/infra/search_gateway.py": {RULE_ONE_PATH, RULE_KIND_TERM}
    }


def test_an_index_the_guard_cannot_read_is_not_a_finding(tree):
    """The platform console's read-only query route is the real shape of this case.

    The index comes from the operator's request, so nothing in the module names a
    family: the listing that *does* name one (``asset-search-*``) is a
    finding, and the generic query beside it is not. Without this the console could
    never leave the allowlist, because an operator-named index is not static text.
    """
    tree(
        "backend/src/platform_ops/api/services/opensearch_console.py",
        """
        VECTOR_INDEX_PATTERN = "asset-search-*"

        def _client():
            from opensearch_client import get_client

            return get_client()

        def run(params):
            client = _client()
            return {
                "count": client.count(index=params["index"]),
                "mapping": client.indices.get_mapping(index=params["index"]),
                "health": client.cluster.health(),
                "vectors": client.cat.indices(index=VECTOR_INDEX_PATTERN, format="json"),
            }
        """,
    )
    findings_by_line = {
        found.line: found.operation
        for found in findings(tree.trees)[
            "backend/src/platform_ops/api/services/opensearch_console.py"
        ]
    }
    assert list(findings_by_line.values()) == ["indices"], findings_by_line


def test_a_family_name_handed_to_a_same_domain_helper_is_seen(tree):
    """The Collections read: the module that chooses the index owns the finding."""
    tree(
        "backend/src/collections/domain/rule_matching.py",
        """
        def matching_asset_ids(client, tenant, rule, *, index, fail_on_truncation=False):
            body = {"query": {"bool": {"filter": [{"term": {"tenant_id": tenant}}]}}}
            return client.search(index=index, body=body)
        """,
    )
    tree(
        "backend/src/collections/api/dependencies.py",
        """
        import os

        from domain.rule_matching import matching_asset_ids

        def match(tenant, rule):
            from opensearch_client import get_client

            index = os.environ.get("OPENSEARCH_ASSET_INDEX", "content-search")
            return matching_asset_ids(get_client(), tenant, rule, index=index)
        """,
    )
    assert scan(tree.trees) == {
        "backend/src/collections/api/dependencies.py": {RULE_ONE_PATH, RULE_KIND_TERM}
    }


def test_a_document_handed_over_does_not_make_the_helpers_index_a_family(tree):
    """Search telemetry: the caller's document mentions a projection; the index is not one."""
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        import os

        def record_telemetry(document):
            from opensearch_client import get_client

            alias = os.environ.get("SEARCH_TELEMETRY_ALIAS", "")
            if not alias:
                return False
            get_client().index(index=alias, body=document)
            return True
        """,
    )
    tree(
        "backend/src/search/api/routes/content_search.py",
        """
        from infra.search_gateway import record_telemetry

        def log(tenant_id):
            record_telemetry(document={"tenant_id": tenant_id, "index": "asset-search-read"})
        """,
    )
    assert scan(tree.trees) == {}


def test_dependency_trees_are_not_scanned(tree):
    """A virtualenv under backend/src is not ours to fix (see :func:`_is_vendored`)."""
    tree(
        "backend/src/auth/custom_authorizer/.venv/lib/site-packages/thing/client.py",
        """
        def run(client, tenant, body):
            return client.search(index=f"assets_{tenant}_read", body=body)
        """,
    )
    assert scan(tree.trees) == {}
    assert _is_vendored(REPO_ROOT / "backend/src/auth/custom_authorizer/.venv/x/y.py")
    assert _is_vendored(pathlib.Path("backend/src/a/site-packages/opensearchpy/client.py"))
    assert not _is_vendored(pathlib.Path("backend/src/assets/infra/repositories.py"))
    assert not _is_vendored(pathlib.Path("backend/src/venvy/handler.py"))


def test_another_domains_search_mappings_is_not_a_family_name_module(tree):
    """``infra.search_mappings`` is a different file in templates, pipelines and nodes."""
    tree(
        "backend/src/templates/infra/search_gateway.py",
        """
        from infra.search_mappings import TEMPLATES_MAPPING

        def run(client, index, body):
            return client.search(index=index, body=body)
        """,
    )
    assert scan(tree.trees) == {}


def test_a_local_assert_document_matches_does_not_count(tree):
    """A domain-local helper of the same NAME is not the shared one.

    Search's deleted ``infra.tenant_routing`` had exactly this shape — its own
    ``resolve_write_target`` and ``assert_document_matches`` over the projection names —
    and the module is gone, which is why this is written as a synthetic tree rather than
    a reference to it. What the test holds is the rule, not the module: a write checked
    by a helper the guard cannot see is a write the guard must still refuse, or any
    domain could opt out by naming a local function after the shared one.
    """
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        from infra.local_routing import assert_document_matches, resolve_write_target

        def write(client, tenant, doc):
            target = resolve_write_target(document_kind="asset", tenant_id=tenant)
            assert_document_matches(target, doc)
            client.index(index=f"assets_{tenant}_write", id=doc["asset_id"], body=doc)
        """,
    )
    assert scan(tree.trees) == {f"{_INDEXERS}/search_gateway.py": {RULE_ONE_PATH, RULE_KIND_TERM}}


def test_a_non_opensearch_call_named_like_an_operation_is_not_one(tree):
    """``re.search``, ``dict.get`` and a repository ``delete`` are not OpenSearch calls."""
    tree(
        "backend/src/assets/workers/reconcile_index/logic.py",
        """
        import re

        from shared_utilities import content_indexes

        _ROW = re.compile(r"^CONTENTINDEX#(?P<family>assets|entities)#(?P<tenant>.+)$")

        def parse(row, repository):
            match = _ROW.search(row["SK"])
            repository.delete(row["PK"])
            return content_indexes.parse_name(match.group("tenant")) if match else None
        """,
    )
    assert scan(tree.trees) == {}


def test_the_engine_asymmetry_the_two_rules_answer(tree):
    """The U0 fact that makes rule (a) and rule (b) independent (tasks.md section 7).

    An alias filter applies to a by-query operation and not to a by-id one. So:

    * a by-query call may carry its kind term and still break rule (a), because the
      request is still built outside the one path (left-hand module);
    * a by-id write may go through ``resolve_write_target``, so rule (a) is satisfied
      and no filter or query is evaluated at all, and still break rule (b), because
      only ``assert_document_matches`` can refuse a foreign document there (right-hand
      module).

    Neither rule catches the other's case, which is why 20.5 item 10 has two.
    """
    tree(
        "backend/src/search/infra/search_gateway.py",
        """
        from opensearch_client import get_client

        def by_query(tenant):
            body = {"query": {"bool": {"filter": [
                {"term": {"tenant_id": tenant}},
                {"term": {"document_kind": "segment"}},
            ]}}}
            return get_client().delete_by_query(index=f"segments_{tenant}_write", body=body)
        """,
    )
    tree(
        f"{_INDEXERS}/search_gateway.py",
        """
        from shared_utilities.content_indexes import DocumentKind, resolve_write_target

        def by_id(client, tenant, doc):
            target = resolve_write_target("assets", tenant, DocumentKind.ASSET)
            client.index(index=target.index, id=doc["asset_id"], body=doc)
        """,
    )
    assert scan(tree.trees) == {
        # The kind term is in the body, and the alias filter would have scoped it too —
        # and it is still rule (a): the request was not built by content_indexes.
        "backend/src/search/infra/search_gateway.py": {RULE_ONE_PATH},
        # The target came from content_indexes, so rule (a) is satisfied; no filter
        # applies to a by-id write, so rule (b) wants assert_document_matches.
        f"{_INDEXERS}/search_gateway.py": {RULE_KIND_TERM},
    }

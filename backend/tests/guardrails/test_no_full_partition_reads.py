"""Guardrail (live-source-read-efficiency R1/R2/R10): no NEW read of a whole partition.

A live source's partition grows for as long as it is watched — a window a minute, for
months. A ``Query`` whose ``KeyConditionExpression`` names only the partition key
reads every item under it, so its cost grows with the source's age; a
``FilterExpression`` on such a read hides that growth from the caller. The spec's
design (the design notes) is that
every read is either a small collection read whole by key range or a large one read by
a bounded range, and this test is how that stays true after the fix.

This is an AST/source scan in the style of ``test_no_unscoped_tenant_scan.py``. For
every ``.query(...)`` / ``_query_all(...)`` call in the live-source code paths
(:data:`SCANNED_GLOBS`) it finds the ``KeyConditionExpression`` — given directly, or
through one level of local indirection (``kwargs = {...}`` / ``query(**kwargs)``, a
``condition = Key(...)`` variable) — and the read is a **full-partition read** when the
condition names the hash key alone:

* boto3 form: exactly one ``Key(...)`` call in the expression (no ``& Key("SK")...``);
* string form: no ``AND`` in the expression.

Such a read PASSES only when the call carries a ``Limit`` (a bounded page) or when
``{file}::{function}`` is on :data:`ALLOWLIST` with its reason. The allowlist may only
SHRINK: an entry whose read stops being full-partition fails the test until it is
removed, so the list cannot rot (the ``KNOWN_FAILING`` pattern of the CI scripts).

Limits, stated: the scan resolves one level of indirection inside the enclosing
function; a condition built by a helper in another function is not seen (none exists
today — the positive controls below pin the shapes that are). A ``Key("SK")`` condition
that is itself unbounded (``begins_with`` on a growing family such as a whole segment
lane) is NOT caught here; that is the cost test's job
(``tests/assets/test_read_cost_is_bounded.py``).
"""

from __future__ import annotations

import ast
import pathlib
from dataclasses import dataclass

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: The live-source code paths. Everything the spec's hot paths touch.
SCANNED_GLOBS: tuple[str, ...] = (
    "backend/src/assets/**/*.py",
    "backend/src/connectors/**/*.py",
    "backend/src/media/**/*.py",
    "layers/shared-utilities/python/shared_utilities/live_sources/**/*.py",
    "extensions/connectors/tams/**/src/**/*.py",
)

_VENDORED_DIR_NAMES: frozenset[str] = frozenset(
    {".venv", "venv", ".tox", ".nox", "site-packages", "node_modules", "__pycache__", "tests"}
)

#: ``{repo-relative path}::{function}`` of every full-partition read that is known and
#: justified. SHRINK-ONLY: an entry that stops violating fails
#: ``test_allowlist_entries_still_violate``. Each reason says why the whole partition is
#: the right unit, or which spec task removes the read.
ALLOWLIST: dict[str, str] = {
    # --- Asset identifiers ----------------------------------------------------------
    "backend/src/assets/infra/repositories.py::lookup_identifiers": (
        "Lookup: the partition is one (tenant, scope, normalised value) pointer, with one "
        "row per asset that carries that name. It is as small as the number of assets "
        "sharing one filename or clip name."
    ),
    # --- Asset downloads (main's download-jobs table; merged into this guardrail) -----
    "backend/src/assets/infra/download_jobs_repository.py::delete_job": (
        "Delete: the partition is one download job (its header, file and render rows), "
        "and deleting the job deletes all of them."
    ),
    "backend/src/assets/infra/download_jobs_repository.py::rendering_jobs": (
        "Sweep: the GSI2 RENDERING partition holds only jobs being rendered right now, so "
        "it is bounded by in-flight work, not by history."
    ),
    "backend/src/assets/infra/download_jobs_repository.py::stale_jobs": (
        "Sweep: the GSI2 PROCESSING partition holds only jobs being zipped right now, so "
        "it is bounded by in-flight work, not by history."
    ),
    "backend/src/assets/infra/download_jobs_repository.py::find_ready_by_hash": (
        "Dedup lookup over one user's jobs (GSI1 owner partition), bounded by the table's "
        "TTL (expires_at, zip retention days). Grows with a user's recent downloads; a "
        "selection-hash key would make it a point read."
    ),
    # --- Deletion and erasure: the whole partition IS the unit of work -----------------
    "backend/src/assets/infra/repositories.py::permanently_delete": (
        "Purge: deleting an asset deletes every item under its partition. Allowlisted "
        "purge read; task 2.6 walks the LANE# directory as well."
    ),
    "backend/src/assets/infra/repositories.py::read_asset_partition": (
        "Purge: the trash-purge worker reads every row of the asset being purged to find "
        "the derived files and identity pointers it owns outside the partition, before "
        "permanently_delete removes the rows."
    ),
    "backend/src/assets/infra/repositories.py::find_relationships_to": (
        "Delete-integrity guard: refuses to delete an asset that another asset points "
        "at. Bounded callers use find_relationships_to_page."
    ),
    "backend/src/assets/infra/lane_repository.py::_purge_lanes": (
        "Purge: deleting an asset deletes every item of each of its lanes, found through "
        "the LANE# directory. Allowlisted purge read."
    ),
    "backend/src/assets/infra/lane_repository.py::_redact_field": (
        "Erasure: clearing a person's id must reach every image of the lane — production "
        "chunks, the history a revert or restore could bring back, and staged pending rows "
        "— so it reads the lane partition whole. Allowlisted erasure read; "
        "task 2.7 narrows it to the chunks the rollup ledger names when it has them."
    ),
    # --- Bounded partitions: small by construction, read whole on purpose ---------------
    "backend/src/assets/infra/repositories.py::list_namespace_eligibility": (
        "One row per segment namespace a tenant (or the platform) has; tens of rows, read "
        "once per indexer batch. Bounded by the namespace registry, not by media."
    ),
    "backend/src/assets/infra/repositories.py::find_components_by_hash": (
        "GSI1 lookup of the components sharing one content hash: the duplicates of one "
        "file. Bounded by how many copies of a file a tenant holds."
    ),
    "backend/src/connectors/api/tenant_erasure_worker.py::_connector_ids": (
        "Tenant erasure: the ids of one deleted tenant's connectors (GSI1 TENANT# "
        "partition), read once per erasure. A tenant has a handful of connectors; the "
        "deletion needs every one of them."
    ),
    "backend/src/connectors/api/tenant_erasure_worker.py::_delete_partition": (
        "Tenant erasure: deletes every row under one connector's own partition (its INFO, "
        "source and state rows), then reads again until it is empty. The point is to read "
        "all of it; the partition is one connector's."
    ),
    "backend/src/connectors/api/repository.py::get_latest_version": (
        "The published versions of one connector type (GSI1 TYPE# partition): a handful "
        "of rows per type, growing only with releases."
    ),
    "backend/src/connectors/api/repository.py::list_latest_versions": (
        "The VERSION catalog partition: one row per published connector version across "
        "all types; grows only with releases."
    ),
    "backend/src/assets/infra/repositories.py::list_open_placement_requests": (
        "Main's GSI1 open-restore index (GSI1PK=TIERREQ#OPEN): a sparse partition that "
        "holds only placement/retrieval requests still open — a closed one is removed "
        "from it — paged to `limit`, oldest first, by the scheduled restore sweep. Not a "
        "request path; the open set, not the asset history, bounds it."
    ),
    "backend/src/assets/infra/repositories.py::list_open_tier_bulks": (
        "Main's GSI1 open-tier-bulk index (GSI1PK=TIERBULK#OPEN): a sparse partition of "
        "the bulk tier jobs still open, paged to `limit` by the scheduled tier sweep. "
        "Same shape and rationale as list_open_placement_requests above."
    ),
}


@dataclass(frozen=True)
class FullPartitionRead:
    path: str
    function: str
    line: int
    form: str

    @property
    def key(self) -> str:
        return f"{self.path}::{self.function}"


def _scanned_files() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for glob in SCANNED_GLOBS:
        for path in REPO_ROOT.glob(glob):
            if (
                path.is_file()
                and not any(p in _VENDORED_DIR_NAMES for p in path.parts)
                # the controls below write (and delete) these in parallel workers
                and not path.name.startswith("_guardrail_control_")
            ):
                out.append(path)
    return sorted(set(out))


def _is_query_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr in {"query", "_query_all"}
    return False


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _starred_kwargs(call: ast.Call) -> list[str]:
    return [
        kw.value.id for kw in call.keywords if kw.arg is None and isinstance(kw.value, ast.Name)
    ]


def _assignments(fn: ast.AST, name: str) -> list[ast.expr]:
    """Every value assigned to ``name`` inside ``fn`` (plain and annotated assignments)."""
    out: list[ast.expr] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    out.append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name) and node.target.id == name:
                out.append(node.value)
    return out


def _dict_value(d: ast.expr, key: str) -> ast.expr | None:
    if isinstance(d, ast.Dict):
        for k, v in zip(d.keys, d.values, strict=True):
            if isinstance(k, ast.Constant) and k.value == key:
                return v
    return None


def _subscript_assignments(fn: ast.AST, name: str, key: str) -> list[ast.expr]:
    """``name["key"] = value`` inside ``fn``."""
    out: list[ast.expr] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == key
                ):
                    out.append(node.value)
    return out


def _resolve(fn: ast.AST, call: ast.Call, name: str) -> list[ast.expr]:
    """The expression(s) passed as keyword ``name``, through ``**kwargs`` dicts."""
    direct = _keyword(call, name)
    if direct is not None:
        return [direct]
    out: list[ast.expr] = []
    for kwargs_name in _starred_kwargs(call):
        for assigned in _assignments(fn, kwargs_name):
            value = _dict_value(assigned, name)
            if value is not None:
                out.append(value)
        out.extend(_subscript_assignments(fn, kwargs_name, name))
    return out


def _key_calls(expr: ast.expr) -> int:
    """How many ``Key(...)`` constructor calls the condition expression contains."""
    return sum(
        1
        for node in ast.walk(expr)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Key"
    )


def _condition_is_pk_only(fn: ast.AST, expr: ast.expr) -> bool | None:
    """True when the condition names the hash key alone, False when it has a sort-key
    clause, None when undecidable (not a Key() expression or string)."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return " and " not in expr.value.lower()
    if isinstance(expr, ast.Name):
        # `condition = Key(...)` then maybe `condition = condition & Key(...)`; the
        # weakest assignment decides, since any branch may be the one that runs.
        verdicts = [_condition_is_pk_only(fn, a) for a in _assignments(fn, expr.id)]
        if not verdicts or any(v is None for v in verdicts):
            return None
        return any(verdicts)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitAnd):
        # `Key(PK) & Key(SK)`, or `name & Key(...)`: a second clause joined to a hash-key
        # condition is a sort-key clause. (A `&` of two non-Key operands is undecidable.)
        return False if _key_calls(expr) >= 1 else None
    keys = _key_calls(expr)
    if keys == 0:
        return None
    return keys == 1


def find_full_partition_reads(paths: list[pathlib.Path]) -> list[FullPartitionRead]:
    out: list[FullPartitionRead] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for call in ast.walk(fn):
                if not isinstance(call, ast.Call) or not _is_query_call(call):
                    continue
                if _keyword(call, "Limit") is not None or any(_resolve(fn, call, "Limit")):
                    continue  # a bounded page
                for expr in _resolve(fn, call, "KeyConditionExpression"):
                    verdict = _condition_is_pk_only(fn, expr)
                    if verdict:
                        form = "string" if isinstance(expr, ast.Constant) else "boto3"
                        out.append(FullPartitionRead(rel, fn.name, call.lineno, form))
    return out


@pytest.fixture(scope="module")
def reads() -> list[FullPartitionRead]:
    files = _scanned_files()
    assert files, "the scanned globs matched no files; the guardrail would be vacuous"
    return find_full_partition_reads(files)


def test_no_unlisted_full_partition_reads(reads: list[FullPartitionRead]) -> None:
    offenders = sorted({r.key for r in reads} - set(ALLOWLIST))
    assert not offenders, (
        "Full-partition reads (a KeyConditionExpression on the hash key alone, no Limit) "
        "outside the allowlist:\n  "
        + "\n  ".join(f"{r.key} (line {r.line}, {r.form})" for r in reads if r.key in offenders)
        + "\nAdd a sort-key condition or a Limit, or allowlist with a reason "
        "(the design notes)."
    )


def test_allowlist_entries_still_violate(reads: list[FullPartitionRead]) -> None:
    """Shrink-only: an entry whose read is now bounded must be removed."""
    live = {r.key for r in reads}
    stale = sorted(set(ALLOWLIST) - live)
    assert not stale, (
        "ALLOWLIST entries that no longer read a whole partition — remove them:\n  "
        + "\n  ".join(stale)
    )


# --- controls: the detector sees what it claims to see ------------------------------

_POSITIVE_BOTO3 = """
def f(self, tenant_id, asset_id):
    return self._query_all(KeyConditionExpression=Key("PK").eq(asset_pk(tenant_id, asset_id)))
"""
_POSITIVE_STRING = """
def f(self):
    return self._table.query(KeyConditionExpression="PK = :pk", ExpressionAttributeValues={":pk": 1})
"""
_POSITIVE_KWARGS = """
def f(self):
    kwargs = {"KeyConditionExpression": Key("GSI1PK").eq("x"), "IndexName": "GSI1"}
    return self._table.query(**kwargs)
"""
_POSITIVE_WEAK_BRANCH = """
def f(self, edge_type):
    condition = Key("GSI1PK").eq("x")
    if edge_type:
        condition = condition & Key("GSI1SK").begins_with(edge_type)
    return self._table.query(IndexName="GSI1", KeyConditionExpression=condition)
"""
_NEGATIVE_SK = """
def f(self):
    return self._query_all(KeyConditionExpression=Key("PK").eq("a") & Key("SK").begins_with("REP#"))
"""
_NEGATIVE_STRING_AND = """
def f(self):
    return self._table.query(KeyConditionExpression="PK = :pk AND begins_with(SK, :p)")
"""
_NEGATIVE_LIMIT = """
def f(self):
    return self._table.query(KeyConditionExpression=Key("PK").eq("a"), Limit=2)
"""
_NEGATIVE_LIMIT_KWARGS = """
def f(self):
    kwargs = {"KeyConditionExpression": Key("PK").eq("a"), "Limit": 5}
    return self._table.query(**kwargs)
"""


@pytest.mark.parametrize(
    ("source", "expect"),
    [
        (_POSITIVE_BOTO3, 1),
        (_POSITIVE_STRING, 1),
        (_POSITIVE_KWARGS, 1),
        (_POSITIVE_WEAK_BRANCH, 1),
        (_NEGATIVE_SK, 0),
        (_NEGATIVE_STRING_AND, 0),
        (_NEGATIVE_LIMIT, 0),
        (_NEGATIVE_LIMIT_KWARGS, 0),
    ],
)
def test_detector_controls(source: str, expect: int) -> None:
    import uuid

    # Inside the repo (the detector keys on repo-relative paths), uniquely named so the
    # parametrised cases can run in parallel.
    target = REPO_ROOT / "backend" / "src" / "assets" / f"_guardrail_control_{uuid.uuid4().hex}.py"
    try:
        target.write_text(source, encoding="utf-8")
        found = find_full_partition_reads([target])
    finally:
        target.unlink(missing_ok=True)
    assert len(found) == expect, found

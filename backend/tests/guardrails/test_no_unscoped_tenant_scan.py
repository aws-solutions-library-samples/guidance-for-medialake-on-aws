"""Guardrail: no NEW unscoped cross-tenant scan.

Tenant isolation is "absolute by construction" primarily at the data layer: every
tenant item lives under ``PK = TENANT#{tenantId}`` and reads are scoped to the
caller's tenant. A ``.scan()`` bypasses the partition key, so an *unscoped* scan
of a tenant-partitioned table is a latent cross-tenant read — exactly the failure
this story locks out.

This is an AST/source scan (mirroring the style of
``test_no_module_level_aws_sdk.py`` and ``test_tenant_from_token_only.py``). For
every ``.scan(...)`` call anywhere under ``backend/src`` it:

* **PASSES** if the scan's ``FilterExpression`` references ``tenant_id`` (the
  tenant-scoped-scan pattern — e.g. ``assets/infra/repositories.py`` builds
  ``Attr("tenant_id").eq(tenant_id)`` and forwards it as ``scan(**kwargs)``), or
* **PASSES** if the containing file is on the explicit :data:`_ALLOWLISTED_SCANS`
  set (intentional platform/admin/migration/worker sweeps that read across
  tenants on purpose — see the inline rationale on each entry), or
* **FAILS** otherwise, telling the author to scope the scan by ``tenant_id`` or
  justify it on the allowlist.

## Scope

The scan covers the **whole** ``backend/src`` tree (not just ``infra/`` /
``repository.py``) so that every sanctioned sweep on the allowlist is *live* and
a new unscoped scan cannot hide in a worker, migration, or route module. The
allowlist is keyed on repo-relative POSIX path — stable across renames, the same
approach as ``_ALLOWLISTED_ROUTES`` in ``test_tenant_from_token_only.py``.

## What "references tenant_id" means (and its documented limit)

A scan is treated as tenant-scoped when the expression assigned to its
``FilterExpression`` — after resolving one level of local-variable indirection
(``filt = Attr("tenant_id")...`` / ``kwargs = {"FilterExpression": filt}`` /
``scan(**kwargs)``) — contains a string literal ``"tenant_id"``. The real
tenant-scoped scans use ``Attr("tenant_id").eq(...)``, so this is exact for them.
A scan that hides the tenant column behind ``ExpressionAttributeNames`` (so the
literal ``"tenant_id"`` lives in the names map, not the FilterExpression) would be
flagged; that pattern is not used for tenant scoping in this codebase and, if it
ever is, the author should scope with ``Attr("tenant_id")`` or allowlist with a
rationale. Conservative-by-design: unknown/unresolvable → flag.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.tenant_guard import validate_tenant_pk

# This file lives at backend/tests/guardrails/test_no_unscoped_tenant_scan.py,
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SRC_GLOB = "backend/src/**/*.py"

# Directory names that hold code we did not write. The glob above walks the whole
# tree, and a virtualenv can legitimately live INSIDE it — the domain-test runner
# creates ``backend/src/auth/custom_authorizer/.venv`` when it runs the authorizer
# as its own package. Without this filter the guardrail scans site-packages and
# flags third-party ``.scan()`` calls (moto, pygments, sympy, ...), so simply
# running the repo's own test script produced ten failures that no author could
# act on: the fix would be to edit someone else's dependency.
#
# Matched on any path component, so a nested or differently-named env is caught
# too. First-party code never lives under these names.
_VENDORED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        ".tox",
        ".nox",
        "site-packages",
        "node_modules",
        "__pycache__",
    }
)


def _is_vendored(path: pathlib.Path) -> bool:
    """Whether ``path`` sits inside a dependency/virtualenv tree rather than our source."""
    return any(part in _VENDORED_DIR_NAMES for part in path.parts)


# Repo-relative POSIX paths of files whose ``.scan()`` calls are INTENTIONAL
# cross-tenant / offline sweeps. Each is a platform/admin surface, an offline
# migration, or a scheduled worker that legitimately reads across tenants (or by
# a non-tenant key). A new unscoped scan added to any OTHER file will fail this
# guardrail; adding one here requires the rationale below to be extended.
_ALLOWLISTED_SCANS: frozenset[str] = frozenset(
    {
        # Platform/admin sweeps — list all tenants (there is no caller tenant to
        # scope by; these back platform-admin tenant administration).
        "backend/src/tenants/infra/repository.py",  # list_tenants
        "backend/src/config/api/repository.py",  # list_tenants
        "backend/src/users/api/routes/admin_users.py",  # list_available_tenants (tenant picker)
        # Offline, all-tenant migrations (run by an operator, not in request path).
        "backend/src/permissions/migration/migrate_camelcase_items.py",
        # Gives every representation registered before version ids its first version.
        "backend/src/assets/migration/backfill_representation_versions.py",
        # Scheduled workers / retention sweeps — operate over all tenants by design.
        # Tenant erasure: scans for one deleted tenant's TENANT#{t}#USER#* partitions
        # (scoped by partition-key prefix, which this check cannot see).
        "backend/src/users/workers/deprovision_tenant/handler.py",
        # Me erasure: the same prefix-scoped scan over the Me table.
        "backend/src/me/workers/erase_user_data/handler.py",
        "backend/src/config/workers/satellite_layer_sync/handler.py",
        "backend/src/config/workers/satellite_artifact_sync/handler.py",
        # Which satellites share an account+region foundation, across owners (the
        # PLATFORM satellite AI Models uses and a tenant's): ids and owners only.
        "backend/src/config/infra/satellite_footprint.py",
        # Runtime-model location agent (runs in the location account): a COUNT of its own
        # location's desired-state table (keys DEPLOYMENT#<id>, no tenant partition) to
        # prove the location holds nothing before cleanup empties it.
        "backend/src/models/runtime/location_code/modelctl_agent/handler.py",
        # Collections scheduled-sweep enumeration. A bare EventBridge schedule
        # carries no tenant, so rule evaluation and the soft-delete purge need to
        # enumerate work across tenants. This module is the ONLY cross-tenant
        # reader in the service and is deliberately fenced: a separate class from
        # the tenant-scoped CollectionsRepository, importable only by workers
        # (enforced by tests/collections/test_sweep_isolation.py), returning an
        # identifier-only projection (no names, metadata, or sharing maps), and
        # yielding the tenant read off each row so every resulting read/write runs
        # inside one tenant's scope.
        "backend/src/collections/infra/sweep.py",
        "backend/src/pipelines/workers/stale_detector/handler.py",
        "backend/src/connectors/workers/sync/completion/handler.py",
        "backend/src/audit/workers/purge_old_events/handler.py",
        "backend/src/integrations/workers/rotation_reminder/handler.py",
        # Draft retention sweep — deletes PIPELINE_DRAFT rows past retention that no
        # hot-window execution still references. Filters on the draft row type; there
        # is no caller tenant on a schedule, and per-tenant queries would mean one
        # query per tenant per pass to find rows that are sparse by design.
        "backend/src/pipelines/workers/draft_sweep/handler.py",
        # Fleet revalidation — revalidates every pipeline in the deployment. Already
        # queries ONE tenant partition when the event names a tenant (see the
        # KeyConditionExpression branch above the scan); the scan is only the
        # explicit fleet-wide mode, and is filtered to TENANT#/PIPELINE# rows.
        "backend/src/pipelines/workers/fleet_revalidation/handler.py",
        # Automatic node patch adoption (extension-versioning R14): a NodeCreated
        # event names a node version, not a tenant, and every deployed pipeline in
        # the fleet that pins that node is a candidate. Worker-only, event-driven,
        # filtered to status=deployed; the per-pipeline work is scoped by the row's
        # own tenant_id. Same shape as fleet_revalidation directly above.
        "backend/src/pipelines/workers/adopt_node_patch/handler.py",
        # Service-identity fleet redeploy — the deploy-time migration re-deploys every
        # deployed pipeline so its node and trigger Lambdas carry the code that sends
        # the signed identity proof. Invoked only by the migration custom resource
        # (no request path, no caller tenant), filtered to status=deployed PIPELINE
        # rows; each redeploy runs under the row's own tenant_id. Same shape as
        # adopt_node_patch directly above.
        "backend/src/pipelines/workers/fleet_redeploy/handler.py",
        # On-demand pipeline reindex — drops the OpenSearch index and rebuilds every
        # document from the whole pipelines table. Same shape as the templates
        # projector below; an operator action, never on the stream/request path.
        "backend/src/pipelines/workers/pipelines_search_indexer/handler.py",
        # On-demand node-PRESET reindex — the same shape as the pipelines reindex
        # directly above, and for the same reason. Mapping types are immutable once
        # set, so a field that got dynamic-mapped (a write racing an index delete)
        # can only be healed by drop + rebuild, and a rebuild of the nodes-presets
        # index must read every tenant's presets plus the shared system/platform
        # catalog — there is no caller tenant to scope by. Reached ONLY via an
        # explicit {"action": "reindex"} invocation; the stream path this worker
        # normally serves does no scan at all, and each scanned row's own PK is what
        # keys the document it writes, so nothing is read into another tenant's scope.
        "backend/src/nodes/workers/nodes_search_indexer/handler.py",
        # Playback-state projection rebuild — backfills the projection for every
        # tenant's executions, reading each row's own tenant_id to key what it
        # writes. A backfill of all tenants cannot be scoped to one.
        "backend/src/pipelines/workers/playback_state_rebuild/handler.py",
        # Connector liveness probe — scheduled health signal over every connector in
        # the deployment (SK = INFO rows, capped at MAX_CONNECTORS). Per-connector
        # follow-up reads ARE tenant-scoped (see connector_pk above).
        "backend/src/connectors/workers/liveness_probe/handler.py",
        # Review projection self-heal — rebuilds the whole review index after an
        # outage longer than Streams retention. Invoked on demand with
        # {"action": "reindex"}, never on the stream path, and constructed with a
        # sentinel tenant so it cannot be mistaken for a tenant-scoped repository.
        "backend/src/reviews/infra/repositories.py",
        # Entity-view sweep discovery — list_active_view_partitions answers "which
        # partitions hold a published view", a question ABOUT partitions that no Query
        # can express and that Attr('tenant_id').eq(...) would answer wrongly: the
        # scheduled reconciliation sweep has no caller tenant, and its first version
        # took a hand-maintained partition list and consequently swept zero tenant
        # views. Bounded and non-leaking by construction: ProjectionExpression is "PK"
        # (key data only, never the definition bodies), the row_kind = ACTIVE filter is
        # server-side, and it returns only a set of tenant ids that the sweep passes
        # back into the tenant-scoped reads. Its one caller is
        # entities/workers/revalidate_views/sweep.py::_partitions; no row reaches an
        # HTTP response. NOTE: this file is a large tenant-partitioned repository, so
        # unlike the small single-purpose sweeps above it must not accumulate a second
        # scan on the strength of this entry — scope any new scan by tenant, or move
        # the sweep read into the worker package.
        "backend/src/entities/infra/views_repository.py",
        # On-demand catalog reprojection: drops ml-templates and rebuilds every
        # browse doc from the whole templates table (external catalog rows are
        # platform-owned; internal templates span tenants). An operator action,
        # never on the stream/request path.
        "backend/src/templates/workers/opensearch_projector/handler.py",
        # Auth cache invalidation — scans by the CACHE# PK prefix for one tenant
        # (tenant-scoped by prefix, not by a tenant_id attribute filter).
        "backend/src/auth/custom_authorizer/cache/dynamodb_cache.py",
        # --- Reached from a request path, but no tenant data crosses a boundary. ---
        # These two are the only entries NOT behind a worker/migration/admin surface,
        # so they carry the stricter burden: the cross-tenant read must not be able
        # to return another tenant's data to the caller. Both were checked against
        # their only caller, named below.
        #
        # Note the granularity: an allowlist entry exempts the FILE, so a scan added
        # to either of these later is exempt too, without review. Both files are
        # small and single-purpose today, which is what makes that acceptable; if
        # either grows a second scan, scope it by tenant or split the sweep out
        # rather than inheriting this exemption.
        #
        # sfn_target_repository.list_all: consumed solely by _sync_invoker_policy,
        # which reduces the rows to state-machine ARNs and rewrites the
        # ext-sfn-invoker role policy. That role is per-DEPLOYMENT, so rebuilding it
        # from one tenant's slice would delete every other tenant's statements (and
        # the policy outright when the mutating tenant's last target goes inactive).
        # No row reaches the HTTP response.
        "backend/src/integrations/infra/sfn_target_repository.py",
        # nodes.count_pipeline_usage: returns Select="COUNT" only — an integer, never
        # rows — and guards DELETE of a node TYPE, which lives in the platform
        # partition (_PK = "SYSTEM#NODES"), not a tenant's. Scoping the count to the
        # caller's tenant would under-count and allow deleting a node type another
        # tenant's deployed pipeline still references.
        "backend/src/nodes/infra/repositories.py",
    }
)


def _contains_tenant_id_literal(node: ast.AST) -> bool:
    """Return True if ``node``'s subtree contains a ``"tenant_id"`` string literal.

    Covers ``Attr("tenant_id")`` (boto3 conditions) and string FilterExpressions
    such as ``"tenant_id = :t"``.
    """
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if "tenant_id" in sub.value:
                return True
    return False


def _assignments_of(name: str, scope: ast.AST) -> list[ast.AST]:
    """Return the RHS value nodes of every ``name = ...`` / ``name: T = ...`` in scope."""
    values: list[ast.AST] = []
    for sub in ast.walk(scope):
        if isinstance(sub, ast.Assign):
            for tgt in sub.targets:
                if isinstance(tgt, ast.Name) and tgt.id == name:
                    values.append(sub.value)
        elif isinstance(sub, ast.AnnAssign):
            if isinstance(sub.target, ast.Name) and sub.target.id == name and sub.value is not None:
                values.append(sub.value)
    return values


def _filter_expr_nodes_from_dict(dict_node: ast.Dict) -> list[ast.AST]:
    """Return value nodes keyed by ``"FilterExpression"`` in a dict literal."""
    out: list[ast.AST] = []
    for key, value in zip(dict_node.keys, dict_node.values, strict=False):
        if isinstance(key, ast.Constant) and key.value == "FilterExpression":
            out.append(value)
    return out


def _resolve_filter_expressions(call: ast.Call, scope: ast.AST) -> list[ast.AST]:
    """Collect the FilterExpression expression nodes reachable from a scan call.

    Handles the three shapes used in the codebase:
      * direct ``scan(FilterExpression=<expr>, ...)``
      * ``kwargs = {"FilterExpression": <expr>}; scan(**kwargs)``
      * ``kwargs["FilterExpression"] = <expr>; scan(**kwargs)``
    One level of ``Name`` indirection is resolved (``filt = <expr>``; the dict
    holds ``Name('filt')``).
    """
    exprs: list[ast.AST] = []

    for kw in call.keywords:
        if kw.arg == "FilterExpression":
            exprs.append(kw.value)
        elif kw.arg is None and isinstance(kw.value, ast.Name):
            # ``scan(**kwargs)`` — find how ``kwargs`` was built in this scope.
            dict_var = kw.value.id
            for rhs in _assignments_of(dict_var, scope):
                if isinstance(rhs, ast.Dict):
                    exprs.extend(_filter_expr_nodes_from_dict(rhs))
            # ``kwargs["FilterExpression"] = <expr>`` subscript assignments.
            for sub in ast.walk(scope):
                if isinstance(sub, ast.Assign):
                    for tgt in sub.targets:
                        if (
                            isinstance(tgt, ast.Subscript)
                            and isinstance(tgt.value, ast.Name)
                            and tgt.value.id == dict_var
                            and isinstance(tgt.slice, ast.Constant)
                            and tgt.slice.value == "FilterExpression"
                        ):
                            exprs.append(sub.value)

    # Resolve one level of Name indirection (``FilterExpression=filt``).
    resolved: list[ast.AST] = []
    for expr in exprs:
        if isinstance(expr, ast.Name):
            assigns = _assignments_of(expr.id, scope)
            resolved.extend(assigns or [expr])
        else:
            resolved.append(expr)
    return resolved


def _is_scan_paginator_source(node: ast.AST) -> bool:
    """True if ``node`` is a ``<client>.get_paginator("scan")`` call.

    A paginated scan (``client.get_paginator("scan").paginate(...)``) reads a
    table the same way ``table.scan(...)`` does, so it must be held to the same
    tenant-scoping rule. This recognises the paginator source (case-insensitive on
    the ``"scan"`` operation name).
    """
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr != "get_paginator":
        return False
    for arg in node.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            if arg.value.lower() == "scan":
                return True
    return False


def _paginate_is_scan(call: ast.Call, scope: ast.AST) -> bool:
    """True if ``call`` is a ``.paginate(...)`` on a scan paginator.

    Handles both the inline chain ``client.get_paginator("scan").paginate(...)``
    and one level of indirection (``paginator = client.get_paginator("scan");
    paginator.paginate(...)``).
    """
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "paginate"):
        return False
    receiver = call.func.value
    # Inline chain: <...>.get_paginator("scan").paginate(...)
    if _is_scan_paginator_source(receiver):
        return True
    # One level of Name indirection: paginator = <...>.get_paginator("scan").
    if isinstance(receiver, ast.Name):
        for rhs in _assignments_of(receiver.id, scope):
            if _is_scan_paginator_source(rhs):
                return True
    return False


def _enclosing_scope(tree: ast.Module, target: ast.AST) -> ast.AST:
    """Return the nearest enclosing function of ``target``, else the module."""
    best: ast.AST = tree
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for sub in ast.walk(node):
                if sub is target:
                    best = node
                    break
    return best


def _violations_in(source: str, filename: str = "<test>") -> list[tuple[int, str]]:
    """Return (lineno, desc) for unscoped ``.scan()`` calls in ``source``.

    A scan is a violation when NONE of its resolved FilterExpression nodes
    references ``tenant_id``. Allowlisting is applied by the caller (by file
    path), mirroring ``test_tenant_from_token_only.py``.
    """
    tree = ast.parse(source, filename=filename)
    violations: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue

        scope = _enclosing_scope(tree, node)

        # A direct ``table.scan(...)`` call.
        if func.attr == "scan":
            desc = "unscoped .scan() — no tenant_id in its FilterExpression"
        # A paginated scan ``client.get_paginator("scan").paginate(...)`` — same
        # read semantics as .scan(), so held to the same tenant-scoping rule.
        elif func.attr == "paginate" and _paginate_is_scan(node, scope):
            desc = "unscoped scan paginator — no tenant_id in its paginate() FilterExpression"
        else:
            continue

        filter_exprs = _resolve_filter_expressions(node, scope)
        tenant_scoped = any(_contains_tenant_id_literal(e) for e in filter_exprs)
        if not tenant_scoped:
            violations.append((node.lineno, desc))

    return violations


def _scan_files() -> list[pathlib.Path]:
    """Every FIRST-PARTY backend/src Python file that contains a scan.

    Includes both direct ``.scan(`` calls and scan paginators
    (``get_paginator("scan")``) so a paginated cross-tenant read cannot hide from
    the guardrail simply by not using the ``.scan(`` literal. Dependency trees are
    excluded (see :data:`_VENDORED_DIR_NAMES`) — this guardrail governs code we
    write, and a third-party scan is neither a finding nor fixable here.
    """
    files: list[pathlib.Path] = []
    for path in sorted(REPO_ROOT.glob(SRC_GLOB)):
        if _is_vendored(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if ".scan(" in text or "get_paginator" in text:
            files.append(path)
    return files


SCAN_FILES: list[pathlib.Path] = _scan_files()


@pytest.mark.parametrize(
    "scan_file",
    SCAN_FILES,
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_no_unscoped_tenant_scan(scan_file: pathlib.Path) -> None:
    """A ``.scan()`` over tenant data must be tenant-scoped or allowlisted.

    Validates: no cross-tenant data scans.
    """
    rel = scan_file.relative_to(REPO_ROOT).as_posix()
    violations = _violations_in(scan_file.read_text(encoding="utf-8"), str(scan_file))

    if rel in _ALLOWLISTED_SCANS:
        # Sanctioned intentional cross-tenant / offline sweep — expected here.
        return

    assert not violations, (
        f"{rel}: found an UNSCOPED .scan() of a tenant-partitioned table. Scope it "
        f"by tenant (add Attr('tenant_id').eq(ctx.tenant_id) to the FilterExpression), "
        f"or — only if it is a genuine platform/admin/migration/worker sweep — add "
        f"{rel!r} to _ALLOWLISTED_SCANS with a rationale.\n"
        + "\n".join(f"  line {lineno}: {desc}" for lineno, desc in violations)
    )


def test_sanity_scan_files_discovered() -> None:
    """The whole-tree glob actually found scan-bearing files (guards a vacuous pass).

    Validates: the guardrail is not silently scanning nothing.
    """
    assert len(SCAN_FILES) >= 10, (
        f"expected many backend/src files to contain .scan(); found {len(SCAN_FILES)} — "
        f"the glob may be broken (vacuous-pass risk)"
    )


def test_dependency_trees_are_not_scanned() -> None:
    """Only first-party code is in scope, even with a virtualenv inside backend/src.

    The domain-test runner creates ``backend/src/auth/custom_authorizer/.venv`` when
    it runs the authorizer as its own package, so ``backend/src/**/*.py`` can reach
    site-packages. Scanning it produced failures naming third-party modules
    (moto, pygments, sympy, ...) that no author of this repo could act on, and it
    made the whole guardrail suite's result depend on whether someone had run the
    tests before. Neither is a finding, so both are out of scope.

    Validates: the guardrail reports actionable findings only.
    """
    vendored = [p for p in SCAN_FILES if _is_vendored(p)]
    assert not vendored, "dependency code must not be scanned: " + ", ".join(
        str(p.relative_to(REPO_ROOT)) for p in vendored[:5]
    )

    # The filter must be by path component, not a substring of the whole path, so a
    # legitimate source file is never dropped for containing a name like "venv".
    assert _is_vendored(REPO_ROOT / "backend/src/auth/custom_authorizer/.venv/x/y.py")
    assert _is_vendored(pathlib.Path("backend/src/a/site-packages/boto3/x.py"))
    assert not _is_vendored(pathlib.Path("backend/src/assets/infra/repositories.py"))
    assert not _is_vendored(pathlib.Path("backend/src/venvy/handler.py"))


def test_allowlisted_scan_files_still_exist() -> None:
    """Every allowlisted file must exist (catch renames that void the allowlist).

    Validates: allowlist stays honest.
    """
    for rel in _ALLOWLISTED_SCANS:
        assert (REPO_ROOT / rel).is_file(), (
            f"Allowlisted scan file {rel!r} not found. If it was renamed, update "
            f"_ALLOWLISTED_SCANS so the guardrail keeps covering it (or drop it if "
            f"the sweep was removed)."
        )


def test_sanctioned_asset_scans_pass_via_tenant_filter() -> None:
    """The sanctioned FilterExpression scan PASSES on its own merit.

    ``assets/infra/repositories.py`` scans (``find_cores_by_connector``) pin ``Attr("tenant_id").eq(tenant_id)`` and are
    forwarded via ``scan(**kwargs)`` — they must be recognised as tenant-scoped
    WITHOUT being on the allowlist (proves the FilterExpression tracer works
    through the ``**kwargs`` indirection).
    """
    assets_repo = REPO_ROOT / "backend/src/assets/infra/repositories.py"
    assert assets_repo.is_file()
    assert assets_repo.relative_to(REPO_ROOT).as_posix() not in _ALLOWLISTED_SCANS
    assert _violations_in(assets_repo.read_text(encoding="utf-8"), str(assets_repo)) == [], (
        "the sanctioned tenant-scoped asset scans were flagged — the FilterExpression "
        "tracer failed to see Attr('tenant_id') through scan(**kwargs)"
    )


# ---------------------------------------------------------------------------
# Test-of-the-test: the detector actually has teeth and does not over-fire.
# ---------------------------------------------------------------------------


def test_detector_flags_unscoped_scan() -> None:
    """A synthetic ``table.scan(Limit=50)`` must be flagged (positive control).

    Prevents the guardrail passing vacuously — the same failure mode called out
    in ``test_tenant_from_token_only.py``.

    Validates: the guardrail has teeth.
    """
    src = "def list_all(table):\n    return table.scan(Limit=50)\n"
    violations = _violations_in(src)
    assert violations, "detector failed to flag an unscoped table.scan(Limit=50)"
    assert violations[0][0] == 2


def test_detector_ignores_direct_tenant_filtered_scan() -> None:
    """A direct ``scan(FilterExpression=Attr("tenant_id").eq(t))`` is NOT flagged.

    Validates: low false-positive on tenant-scoped scans.
    """
    src = (
        "def list_for_tenant(table, t):\n"
        '    return table.scan(FilterExpression=Attr("tenant_id").eq(t))\n'
    )
    assert _violations_in(src) == [], "detector false-positived on a tenant-scoped scan"


def test_detector_ignores_kwargs_indirection_tenant_filtered_scan() -> None:
    """A ``kwargs = {"FilterExpression": filt}; scan(**kwargs)`` scan where ``filt``
    references ``tenant_id`` is NOT flagged (the assets-repo pattern).

    Validates: tracer resolves **kwargs indirection.
    """
    src = (
        "def list_for_tenant(table, t):\n"
        '    filt = Attr("entity_type").eq("core") & Attr("tenant_id").eq(t)\n'
        '    kwargs = {"FilterExpression": filt, "Limit": 50}\n'
        "    return table.scan(**kwargs)\n"
    )
    assert _violations_in(src) == [], "detector false-positived on kwargs-indirected tenant scan"


def test_detector_flags_kwargs_indirection_without_tenant_filter() -> None:
    """A ``scan(**kwargs)`` whose kwargs carry no tenant filter IS flagged.

    Validates: the **kwargs path is not a blanket pass.
    """
    src = (
        "def sweep(table):\n"
        '    kwargs = {"FilterExpression": "entity_type = :et", "Limit": 50}\n'
        "    return table.scan(**kwargs)\n"
    )
    violations = _violations_in(src)
    assert violations, "detector failed to flag a **kwargs scan with no tenant_id filter"


def test_allowlisted_path_membership_suppresses_a_finding() -> None:
    """A file on the allowlist is exempt even with an unscoped scan (proves the
    allowlist branch is the thing suppressing the finding, not a clean detector).

    Validates: allowlist semantics.
    """
    # An allowlisted file's unscoped scan produces violations at the detector
    # level, but the parametrized test returns early for allowlisted rel paths.
    tenants_repo = REPO_ROOT / "backend/src/tenants/infra/repository.py"
    assert tenants_repo.relative_to(REPO_ROOT).as_posix() in _ALLOWLISTED_SCANS
    assert _violations_in(tenants_repo.read_text(encoding="utf-8"), str(tenants_repo)), (
        "expected the allowlisted platform sweep to be an unscoped scan at the "
        "detector level (so the allowlist is doing real work)"
    )


def test_detector_flags_unscoped_scan_paginator() -> None:
    """A ``client.get_paginator("scan").paginate(Limit=50)`` must be flagged.

    Closes the evasion path where a new cross-tenant read is introduced via a
    paginator instead of a direct ``.scan(...)`` call.

    Validates: paginated scans held to the same rule.
    """
    src = 'def sweep(client):\n    return client.get_paginator("scan").paginate(Limit=50)\n'
    violations = _violations_in(src)
    assert violations, "detector failed to flag an unscoped scan paginator"
    assert violations[0][0] == 2


def test_detector_flags_unscoped_scan_paginator_via_variable() -> None:
    """A ``paginator = client.get_paginator("scan"); paginator.paginate(...)`` with
    no tenant filter is flagged (one level of Name indirection).

    Validates: paginator indirection is not a blind spot.
    """
    src = (
        "def sweep(client):\n"
        '    paginator = client.get_paginator("scan")\n'
        "    return paginator.paginate(Limit=50)\n"
    )
    violations = _violations_in(src)
    assert violations, "detector failed to flag an indirected unscoped scan paginator"


def test_detector_ignores_tenant_filtered_scan_paginator() -> None:
    """A scan paginator whose FilterExpression references ``tenant_id`` is NOT flagged.

    Validates: tenant-scoped paginated scans pass.
    """
    src = (
        "def list_for_tenant(client, t):\n"
        '    return client.get_paginator("scan").paginate(\n'
        '        FilterExpression=Attr("tenant_id").eq(t)\n'
        "    )\n"
    )
    assert _violations_in(src) == [], "detector false-positived on a tenant-scoped scan paginator"


def test_detector_ignores_query_paginator() -> None:
    """A ``get_paginator("query")`` paginator is NOT a scan and is NOT flagged.

    Query paginators key on a partition key (already tenant-scoped by design), so
    they are out of scope for the unscoped-scan guardrail.

    Validates: only SCAN paginators are policed.
    """
    src = (
        "def list_for_tenant(client, t):\n"
        '    return client.get_paginator("query").paginate(KeyConditionExpression="pk = :p")\n'
    )
    assert _violations_in(src) == [], "detector false-positived on a query paginator"


# ---------------------------------------------------------------------------
# Positive lock for the repository-level PK guard (defense-in-depth).
# ---------------------------------------------------------------------------


def test_validate_tenant_pk_raises_on_foreign_prefix() -> None:
    """``validate_tenant_pk`` rejects a PK whose prefix != ``TENANT#{expected}#``.

    Ties the repo-level guard (``tenant_guard.py``) to the isolation contract:
    a partition key belonging to another tenant must raise ``TenantMismatchError``.

    Validates: defense-in-depth PK guard.
    """
    foreign_pk = "TENANT#tenant-2#ASSET#a-1"
    with pytest.raises(TenantMismatchError):
        validate_tenant_pk(foreign_pk, "tenant-1")


def test_validate_tenant_pk_accepts_matching_prefix() -> None:
    """``validate_tenant_pk`` accepts a PK with the expected tenant prefix.

    Validates: guard does not over-deny same-tenant PKs.
    """
    own_pk = "TENANT#tenant-1#ASSET#a-1"
    validate_tenant_pk(own_pk, "tenant-1")  # must not raise


# ---------------------------------------------------------------------------
# Request-path scans (live-source-read-efficiency R3 / task 1.2)
# ---------------------------------------------------------------------------
#
# A tenant-scoped scan is still a scan: it reads the WHOLE table and filters, so its
# cost grows with every tenant's data, and on a request path that is a latency and a
# bill the caller never asked for. Request-path modules are the API routes and the
# repositories they call (``backend/src/*/api/**``, ``backend/src/*/infra/**``). Every
# ``.scan(`` there is recorded below with the function that holds it; the ledger may
# only SHRINK (an entry that stops scanning fails ``test_request_path_scan_ledger_is_exact``
# until it is removed), and a new scan on a request path fails
# ``test_no_new_request_path_scan``. Worker modules are the sibling guardrail's business.

_REQUEST_PATH_GLOBS: tuple[str, ...] = ("backend/src/*/api/**/*.py", "backend/src/*/infra/**/*.py")

#: ``{repo-relative path}::{function}`` → why it scans today / which task removes it.
_KNOWN_REQUEST_PATH_SCANS: dict[str, str] = {
    "backend/src/pipelines/infra/pipeline_state_repository.py::_tenant_scan_pages": (
        "Pipeline-state tenant erasure (spec pipeline-state-live-entities): the "
        "tenant-filtered leftover pass after every known pipeline partition is erased. Run "
        "only by tenant erasure, never by an API route; the inspection routes Query."
    ),
    "backend/src/users/api/routes/admin_users.py::_list_active_tenants": (
        "Platform-admin tenant picker: lists every tenant; there is no tenant to scope by."
    ),
    "backend/src/assets/infra/repositories.py::find_cores_by_connector": (
        "Connector deletion finds the connector's assets with a tenant-filtered scan. Spec "
        "task 6.1 replaces it with the sparse GSI3 (TENANT#{t}#CONNECTOR#{c})."
    ),
    "backend/src/collections/infra/repositories.py::_scan_filtered": (
        "Collections list fallback, tenant-filtered; outside this spec."
    ),
    "backend/src/collections/infra/repositories.py::list_collection_types": (
        "Collection types catalogue; outside this spec."
    ),
    "backend/src/collections/infra/sweep.py::iter_collections": (
        "Worker-only sweep enumeration that happens to live under infra/; fenced by "
        "tests/collections/test_sweep_isolation.py."
    ),
    "backend/src/entities/infra/views_repository.py::list_active_view_partitions": (
        "Scheduled sweep discovery (partition list, PK-only projection); see the sibling "
        "allowlist's rationale."
    ),
    "backend/src/integrations/infra/sfn_target_repository.py::list_all": (
        "Satellite Step Functions target registry; outside this spec."
    ),
    "backend/src/nodes/infra/repositories.py::count_pipeline_usage": (
        "Counts deployed pipelines pinning a node across the fleet (admin); outside this spec."
    ),
    "backend/src/pipelines/infra/replay_pointer_repository.py::_scan_pointers": (
        "Replay pointer enumeration; outside this spec."
    ),
    "backend/src/reviews/infra/repositories.py::scan_review_metadata": (
        "Review projection self-heal reindex (on demand); see the sibling allowlist."
    ),
    "backend/src/tenants/infra/repository.py::list_tenants": (
        "Platform-admin tenant list; there is no tenant to scope by."
    ),
    "backend/src/config/infra/satellite_footprint.py::other_live_satellites": (
        "Worker-only footprint query that happens to live under infra/: called solely by "
        "config/workers/satellite_manager/decommission.py to find whether another live "
        "satellite still shares a region/account foundation before deleting it. There is "
        "no index by account+region and no caller tenant (a platform-infrastructure "
        "question), and it projects only satellite ids/owners/status. Same shape as "
        "collections/infra/sweep.py::iter_collections above."
    ),
}


def _request_path_scans() -> set[str]:
    found: set[str] = set()
    for glob in _REQUEST_PATH_GLOBS:
        for path in REPO_ROOT.glob(glob):
            if not path.is_file() or _is_vendored(path):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            rel = path.relative_to(REPO_ROOT).as_posix()
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                for call in ast.walk(fn):
                    if (
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "scan"
                    ):
                        found.add(f"{rel}::{fn.name}")
    return found


def test_no_new_request_path_scan() -> None:
    """A ``.scan(`` on a request path must be in the ledger with a reason (R3)."""
    new = sorted(_request_path_scans() - set(_KNOWN_REQUEST_PATH_SCANS))
    assert not new, (
        "New .scan() on a request path (an API route or a repository it calls):\n  "
        + "\n  ".join(new)
        + "\nQuery a key or a sparse GSI instead, or record it in _KNOWN_REQUEST_PATH_SCANS "
        "with the task that removes it."
    )


def test_request_path_scan_ledger_is_exact() -> None:
    """Shrink-only: an entry whose function no longer scans must be removed."""
    stale = sorted(set(_KNOWN_REQUEST_PATH_SCANS) - _request_path_scans())
    assert not stale, "ledger entries that no longer scan — remove them:\n  " + "\n  ".join(stale)

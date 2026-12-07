"""Catalog boundary tests (Catalog-Driven Deploy).

Three invariants enforced as static source checks:

1. **Stub retirement:** zero references to the deleted node
   stub (``node_stub`` / ``stubs/node_definitions``) anywhere in the
   pipelines source tree.
2. **No execution-time catalog calls:** only design-time
   and deploy-time modules may import ``catalog_client`` — everything a
   running pipeline needs is baked at deploy. Execution-path workers
   (trigger, async-job routers, event ingest, redrive, ...) must not.
3. **Domain purity:** the domain layer stays free of AWS/HTTP imports.
"""

from __future__ import annotations

import re
from pathlib import Path

PIPELINES_SRC = Path(__file__).resolve().parents[2] / "src" / "pipelines"

#: Modules ALLOWED to import the catalog client — design-time (API routes)
#: and deploy-time (deploy worker, fleet re-validation, and the client itself).
_CATALOG_ALLOWED = {
    "infra/catalog_client.py",
    "api/routes/_catalog.py",
    "workers/deploy_pipeline/handler.py",
    "workers/fleet_revalidation/handler.py",
}

#: Execution-path worker packages: they run per pipeline event/execution and
#: must never resolve node truth at runtime.
_EXECUTION_WORKERS = {
    "trigger",
    "async_job_router",
    "stale_job_sweeper",
    # NOTE: wait-for-async-job is intentionally absent. It is a pipeline NODE
    # published from extensions/nodes/, not a worker package under
    # backend/src/pipelines/workers/, so this scan (which only walks that
    # directory) structurally cannot reach it.
    "execution_event_processor",
    "sfn_events_ingest",
    "step_io_ingest",
    "produced_asset_ingest",
    "redrive",
}


def _python_sources() -> list[Path]:
    return [p for p in PIPELINES_SRC.rglob("*.py") if "__pycache__" not in p.parts]


class TestStubRetirement:
    def test_stub_files_deleted(self):
        assert not (PIPELINES_SRC / "stubs" / "node_stub.py").exists()
        assert not (PIPELINES_SRC / "stubs" / "node_definitions").exists()

    def test_zero_stub_references_in_source(self):
        """Equivalent of: grep -r "node_stub|stubs/node_definitions" src/pipelines."""
        pattern = re.compile(
            r"node_stub|stubs[./]node_definitions|from\s+stubs\s+import\s+get_node"
        )
        offenders: list[str] = []
        for path in _python_sources():
            text = path.read_text(encoding="utf-8")
            if pattern.search(text):
                offenders.append(str(path.relative_to(PIPELINES_SRC)))
        assert offenders == [], f"Stale node-stub references: {offenders}"

    def test_stub_package_exports_no_node_functions(self):
        # The whole stubs package is retired: the node stub went with
        # Catalog-Driven Deploy and the review stub with the Review
        # Service. A missing package trivially exports none of these; if it
        # ever returns, it must still not carry the node-catalog functions.
        stub_init_path = PIPELINES_SRC / "stubs" / "__init__.py"
        if not stub_init_path.exists():
            return
        stub_init = stub_init_path.read_text(encoding="utf-8")
        for name in (
            "get_node_definitions",
            "get_node_definition",
            "get_node_schema",
            "get_all_artifact_paths",
            "get_nodes_by_category",
            "get_node_artifact_path",
        ):
            assert name not in stub_init, f"stubs/__init__.py still exports {name}"


class TestNoExecutionTimeCatalogCalls:
    def test_catalog_client_imports_restricted(self):
        import_pattern = re.compile(
            r"^\s*(from\s+\S*catalog_client\s+import|import\s+\S*catalog_client)",
            re.MULTILINE,
        )
        offenders: list[str] = []
        for path in _python_sources():
            rel = str(path.relative_to(PIPELINES_SRC))
            if rel in _CATALOG_ALLOWED:
                continue
            text = path.read_text(encoding="utf-8")
            if import_pattern.search(text):
                offenders.append(rel)
        assert offenders == [], (
            f"catalog_client imported outside design/deploy-time modules: {offenders}"
        )

    def test_execution_workers_never_touch_catalog_or_nodes_api(self):
        pattern = re.compile(r"catalog_client|NODES_SERVICE_URL")
        offenders: list[str] = []
        for worker in _EXECUTION_WORKERS:
            worker_dir = PIPELINES_SRC / "workers" / worker
            if not worker_dir.exists():
                continue
            for path in worker_dir.rglob("*.py"):
                if "__pycache__" in path.parts:
                    continue
                if pattern.search(path.read_text(encoding="utf-8")):
                    offenders.append(str(path.relative_to(PIPELINES_SRC)))
        assert offenders == [], f"Execution-time catalog access detected: {offenders}"


class TestDomainPurity:
    def test_domain_layer_has_no_aws_or_http_imports(self):
        pattern = re.compile(
            r"^\s*(import\s+(boto3|botocore|requests)\b" r"|from\s+(boto3|botocore|requests)[\s.])",
            re.MULTILINE,
        )
        offenders: list[str] = []
        for path in (PIPELINES_SRC / "domain").rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(str(path.relative_to(PIPELINES_SRC)))
        assert offenders == [], f"AWS/HTTP imports in domain layer: {offenders}"

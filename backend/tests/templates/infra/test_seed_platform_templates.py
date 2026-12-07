"""The deploy seeder registers every shipped template under SYSTEM.

Drives the real custom-resource handler (``infra/custom_resources/
seed_platform_templates/handler.py``) against moto, with a synthetic bundle laid
out exactly as the synth-time bundler produces it. The handler is the thing that
runs at deploy; testing a re-implementation of it would verify nothing.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.partitions import SYSTEM_TENANT_ID

_HANDLER_PATH = (
    Path(__file__).resolve().parents[4]
    / "infra"
    / "custom_resources"
    / "seed_platform_templates"
    / "handler.py"
)


def _load_handler_module():
    spec = importlib.util.spec_from_file_location("seed_platform_templates_handler", _HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RELEASE = {
    "api_version": "medialake.release/v1",
    "released_at": "2026-09-06",
    "change_kind": "feature",
    "notes": "Synthetic release for the seeder tests.",
}

_ALPHA_MANIFEST = {
    "api_version": "medialake.templates/v1",
    "kind": "StandaloneResource",
    "metadata": {
        "standalone_resource_id": "alpha-pipeline",
        "name": "Alpha Pipeline",
        "kind": "pipeline",
        "description": "Synthetic hydrated pipeline.",
        "category": "video",
    },
    "spec": {
        "hydration": {"auto": True},
        "declared_version": "1.0.0",
        "body": {"content_type": "application/json", "path": "body.json"},
        "variables": [
            {
                "name": "pipeline_name",
                "substitute_into": "display_name",
                "type": "string",
                "required": False,
                "default": "Alpha Pipeline",
            }
        ],
    },
}

_BETA_MANIFEST = {
    "api_version": "medialake.templates/v1",
    "kind": "StandaloneResource",
    "metadata": {
        "standalone_resource_id": "beta-prompt",
        "name": "Beta Prompt",
        "kind": "prompt",
    },
    "spec": {
        "declared_version": "2.0.0",
        "body": {"content_type": "text/markdown", "path": "body.md"},
        "variables": [{"name": "max_words", "type": "number", "default": 100}],
    },
}

_SUITE_MANIFEST = {
    "api_version": "medialake.templates/v1",
    "kind": "TemplatePackage",
    "metadata": {"package_id": "synthetic-suite", "name": "Synthetic Suite"},
    "spec": {
        "resources": [
            {
                "logical_id": "pipeline.alpha",
                "kind": "pipeline",
                "resource_ref": "alpha-pipeline",
                "version_range": "^1.0.0",
            },
            {
                "logical_id": "prompt.beta",
                "kind": "prompt",
                "resource_ref": "beta-prompt",
                "version_range": "^2.0.0",
            },
        ],
    },
}


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    """A handler bundle laid out exactly as `_bundle_catalog` produces it."""
    catalog = tmp_path / "catalog"

    def _write(
        kind_dir: str,
        entry_id: str,
        version: str,
        manifest: dict,
        body: bytes | None,
        body_name: str = "",
    ):
        target = catalog / kind_dir / entry_id / version
        target.mkdir(parents=True)
        (target / "manifest.json").write_text(json.dumps(manifest, indent=2))
        # Every version directory carries a release record (R2); synth bundles it as JSON.
        (target / "release.json").write_text(json.dumps(_RELEASE, indent=2))
        if body is not None:
            (target / body_name).write_bytes(body)

    _write("resources", "alpha-pipeline", "1.0.0", _ALPHA_MANIFEST, b'{"nodes": []}', "body.json")
    _write("resources", "beta-prompt", "2.0.0", _BETA_MANIFEST, b"limit: ${max_words}\n", "body.md")
    _write("packages", "synthetic-suite", "1.0.0", _SUITE_MANIFEST, None)

    (tmp_path / "catalog-manifest.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "resource",
                        "id": "alpha-pipeline",
                        "version": "1.0.0",
                        "manifest_path": "resources/alpha-pipeline/1.0.0/manifest.json",
                        "release_path": "resources/alpha-pipeline/1.0.0/release.json",
                        "body_path": "resources/alpha-pipeline/1.0.0/body.json",
                    },
                    {
                        "kind": "resource",
                        "id": "beta-prompt",
                        "version": "2.0.0",
                        "manifest_path": "resources/beta-prompt/2.0.0/manifest.json",
                        "release_path": "resources/beta-prompt/2.0.0/release.json",
                        "body_path": "resources/beta-prompt/2.0.0/body.md",
                    },
                    {
                        "kind": "package",
                        "id": "synthetic-suite",
                        "version": "1.0.0",
                        "manifest_path": "packages/synthetic-suite/1.0.0/manifest.json",
                        "release_path": "packages/synthetic-suite/1.0.0/release.json",
                    },
                ]
            }
        )
    )

    templates_dir = tmp_path / "templates" / "alpha-pipeline" / "1.0.0"
    templates_dir.mkdir(parents=True)
    (templates_dir / "body.json").write_text('{"nodes": []}')
    (tmp_path / "hydration-manifest.json").write_text(
        json.dumps(
            {
                "templates": [
                    {
                        "template_id": "alpha-pipeline",
                        "version": "1.0.0",
                        "name": "Alpha Pipeline",
                        "slug": "alpha-pipeline",
                        "description": "Synthetic hydrated pipeline.",
                        "category": "video",
                        "tags": [],
                        # The bundled shape: the FULL declaration per name (the
                        # bare {name: default} flattening dropped substitute_into
                        # and every hydrated pipeline create died on PIPE_004).
                        "variables": {
                            "pipeline_name": {
                                "type": "string",
                                "required": False,
                                "default": "Alpha Pipeline",
                                "substitute_into": "display_name",
                            }
                        },
                    }
                ]
            }
        )
    )

    module = _load_handler_module()
    monkeypatch.setattr(module, "_MANIFEST_PATH", tmp_path / "hydration-manifest.json")
    monkeypatch.setattr(module, "_TEMPLATES_DIR", tmp_path / "templates")
    monkeypatch.setattr(module, "_CATALOG_MANIFEST_PATH", tmp_path / "catalog-manifest.json")
    monkeypatch.setattr(module, "_CATALOG_DIR", catalog)
    return module


def _run(module, request_type="Create"):
    from .test_publisher import BUCKET, TABLE_NAME

    return module.handler(
        {
            "RequestType": request_type,
            "ResourceProperties": {"TableName": TABLE_NAME, "ArtifactsBucketName": BUCKET},
        },
        None,
    )


def _scan_all(harness) -> list[dict]:
    items: list[dict] = []
    kwargs: dict = {}
    while True:
        page = harness.repo.table.scan(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


class TestSeedEverything:
    def test_every_shipped_entry_lands_in_the_system_partition(self, harness, bundle) -> None:
        result = _run(bundle)
        assert result["PhysicalResourceId"] == "seed-platform-templates"

        repo = harness.repo
        # External catalog — resources and the package, through the real gates.
        assert repo.get_standalone_release("alpha-pipeline", "1.0.0") is not None
        assert repo.get_standalone_release("beta-prompt", "2.0.0") is not None
        release = repo.get_package_release("synthetic-suite", "1.0.0")
        assert release is not None
        assert {r.resource_logical_id: r.resource_version for r in release.resolved_resources} == {
            "pipeline.alpha": "1.0.0",
            "prompt.beta": "2.0.0",
        }

        # The hydrated pipeline is additionally an internal template — the plane
        # deploy-time hydration imports from.
        template = repo.get_internal_template(SYSTEM_TENANT_ID, "alpha-pipeline")
        assert template is not None
        assert template.current_version == "1.0.0"

        # The version record keeps the WHOLE declaration, not a bare default —
        # `substitute_into` is what routes a display-name variable away from the
        # body at create time. Flattened, the plan froze it as a body variable
        # and every hydrated pipeline create died on PIPE_004.
        version = repo.get_template_version(SYSTEM_TENANT_ID, "alpha-pipeline", "1.0.0")
        assert version is not None
        assert version.variables["pipeline_name"]["substitute_into"] == "display_name"
        assert version.variables["pipeline_name"]["default"] == "Alpha Pipeline"

        # Every row this seeder wrote lives in TENANT#SYSTEM: one home, one
        # write path for the shipped library.
        for item in _scan_all(harness):
            assert item["PK"] == f"TENANT#{SYSTEM_TENANT_ID}", item["SK"]

    def test_seeded_records_carry_no_scope_or_owner_field(self, harness, bundle) -> None:
        """Scope derives from the partition — never persisted."""
        _run(bundle)
        raw = harness.repo.table.get_item(
            Key={
                "PK": f"TENANT#{SYSTEM_TENANT_ID}",
                "SK": "TEMPLATE#alpha-pipeline#META",
            }
        )["Item"]
        assert "scope" not in raw
        assert "owner_tenant_id" not in raw

    def test_seeding_creates_no_tenant_runtime_resource(self, harness, bundle) -> None:
        """Seeding writes catalog rows only; instantiation is hydration's job.

        Structural: the handler's module source has no import of the destination
        seam and no execute-api call — the seeder *cannot* instantiate, which is a
        stronger fact than 'did not this time'.
        """
        _run(bundle)
        source = _HANDLER_PATH.read_text()
        assert "DestinationClient" not in source
        assert "execute-api" not in source
        assert "start_import" not in source

    def test_rerun_is_a_noop_and_never_mutates_a_published_version(self, harness, bundle) -> None:
        _run(bundle)
        before = {(i["PK"], i["SK"]): i for i in _scan_all(harness)}

        _run(bundle, request_type="Update")
        after = {(i["PK"], i["SK"]): i for i in _scan_all(harness)}

        assert after == before  # byte-identical: no-op means NO write, not a rewrite

    def test_changed_content_at_a_published_version_is_named_not_applied(
        self, harness, bundle, tmp_path, caplog
    ) -> None:
        """The skip used to be silent, so a body edited at a version that had already
        shipped never landed and nothing said so (seen on a dev account)."""
        _run(bundle)
        frozen = harness.repo.get_standalone_release("beta-prompt", "2.0.0")
        (tmp_path / "catalog" / "resources" / "beta-prompt" / "2.0.0" / "body.md").write_bytes(
            b"limit: ${max_words}\nEDITED AFTER PUBLISH\n"
        )

        with caplog.at_level("WARNING"):
            from .test_publisher import BUCKET, TABLE_NAME

            outcome = bundle._publish_catalog(TABLE_NAME, BUCKET)

        assert outcome["drifted"] == ["beta-prompt@2.0.0"]
        assert outcome["published"] == 0
        assert "already published with different content" in caplog.text
        # And still immutable: the record is byte-for-byte what the first seed wrote.
        assert harness.repo.get_standalone_release("beta-prompt", "2.0.0") == frozen

    def test_a_new_version_seeds_without_touching_the_old_one(
        self, harness, bundle, tmp_path
    ) -> None:
        _run(bundle)
        frozen = harness.repo.table.get_item(
            Key={
                "PK": f"TENANT#{SYSTEM_TENANT_ID}",
                "SK": "RESOURCE#beta-prompt#RELEASE#2.0.0",
            }
        )["Item"]

        # Ship 2.1.0 alongside.
        newer = copy.deepcopy(_BETA_MANIFEST)
        newer["spec"]["declared_version"] = "2.1.0"
        target = tmp_path / "catalog" / "resources" / "beta-prompt" / "2.1.0"
        target.mkdir(parents=True)
        (target / "manifest.json").write_text(json.dumps(newer))
        (target / "release.json").write_text(json.dumps(_RELEASE))
        (target / "body.md").write_bytes(b"limit: ${max_words}\n")
        index = json.loads((tmp_path / "catalog-manifest.json").read_text())
        index["entries"].append(
            {
                "kind": "resource",
                "id": "beta-prompt",
                "version": "2.1.0",
                "manifest_path": "resources/beta-prompt/2.1.0/manifest.json",
                "release_path": "resources/beta-prompt/2.1.0/release.json",
                "body_path": "resources/beta-prompt/2.1.0/body.md",
            }
        )
        (tmp_path / "catalog-manifest.json").write_text(json.dumps(index))

        _run(bundle, request_type="Update")
        assert harness.repo.get_standalone_release("beta-prompt", "2.1.0") is not None
        unchanged = harness.repo.table.get_item(
            Key={
                "PK": f"TENANT#{SYSTEM_TENANT_ID}",
                "SK": "RESOURCE#beta-prompt#RELEASE#2.0.0",
            }
        )["Item"]
        assert unchanged == frozen

    def test_a_gate_failure_fails_the_seed_with_a_bounded_report(
        self, harness, bundle, tmp_path
    ) -> None:
        """The gates apply to the seeder exactly as to the API — and the
        failure report survives CloudFormation's 4096-byte response cap."""
        bad = copy.deepcopy(_BETA_MANIFEST)
        bad["spec"]["declared_version"] = "3.0.0"
        # Undeclared body reference — refused by the body↔declaration lint.
        target = tmp_path / "catalog" / "resources" / "beta-prompt" / "3.0.0"
        target.mkdir(parents=True)
        (target / "manifest.json").write_text(json.dumps(bad))
        (target / "body.md").write_bytes(b"limit: ${undeclared_variable}\n")
        index = json.loads((tmp_path / "catalog-manifest.json").read_text())
        index["entries"].append(
            {
                "kind": "resource",
                "id": "beta-prompt",
                "version": "3.0.0",
                "manifest_path": "resources/beta-prompt/3.0.0/manifest.json",
                "body_path": "resources/beta-prompt/3.0.0/body.md",
            }
        )
        (tmp_path / "catalog-manifest.json").write_text(json.dumps(index))

        with pytest.raises(RuntimeError, match="failed to publish") as exc:
            _run(bundle)
        assert len(str(exc.value).encode("utf-8")) < 4096

    def test_delete_retains_everything(self, harness, bundle) -> None:
        _run(bundle)
        before = {(i["PK"], i["SK"]) for i in _scan_all(harness)}
        _run(bundle, request_type="Delete")
        assert {(i["PK"], i["SK"]) for i in _scan_all(harness)} == before


class TestSeederImportSurface:
    def test_the_seeder_imports_without_the_opensearch_layer(self) -> None:
        """The seeder Lambda carries no opensearch-client layer, so its whole
        import chain (handler → Publisher → browse docs) must load with
        ``opensearchpy`` absent. The test venv HAS the package, so absence is
        simulated in a subprocess with an import blocker — this is exactly the
        deploy-time ImportError no ordinary unit test can see.
        """
        import subprocess
        import sys as _sys

        backend_src = Path(__file__).resolve().parents[3] / "src" / "templates"
        layer = Path(__file__).resolve().parents[4] / "layers" / "shared-utilities" / "python"
        probe = f"""
import sys
sys.path.insert(0, {str(backend_src)!r})
sys.path.insert(0, {str(layer)!r})

class _Blocker:
    def find_module(self, name, path=None):
        if name.split(".")[0] in ("opensearchpy", "opensearch_client", "requests"):
            return self
        return None
    def load_module(self, name):
        raise ImportError(f"blocked: {{name}} is not on the seeder Lambda")

sys.meta_path.insert(0, _Blocker())

import infra.publisher  # the seeder's heaviest import — must not touch the index client
import importlib.util
spec = importlib.util.spec_from_file_location("seed_handler", {str(_HANDLER_PATH)!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print("ok")
"""
        result = subprocess.run(  # noqa: S603
            [_sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout


class TestBoundedFailureReport:
    def test_long_reports_truncate_with_a_count(self) -> None:
        module = _load_handler_module()
        failures = [f"entry-{index}@1.0.0: {'x' * 200}" for index in range(40)]
        report = module._bounded_failure_report("failed", failures)
        assert len(report.encode("utf-8")) < 4096
        assert "all 40 failures are in CloudWatch" in report

    def test_short_reports_pass_through_untruncated(self) -> None:
        module = _load_handler_module()
        report = module._bounded_failure_report("failed", ["a@1: boom"])
        assert report == "1 failed: a@1: boom"

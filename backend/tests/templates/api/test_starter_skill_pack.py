"""The starter skill pack: imported through the engine, enabled on arrival.

The pack is ordinary catalog content — a TemplatePackage over ``kind: skill``
resources — so most of the machinery under test is the machinery every other
import uses. What is specific to skills, and therefore to these tests, is the
enablement rule and its ceiling: a skill that lands enabled is exercised with
nobody having reviewed it, so its scopes are bounded at publish (Templates,
all-or-nothing) and again at registration (Agents, which owns enablement).

"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import deps
import pytest
import yaml
from domain.errors import InvalidManifestError
from domain.import_plan import build_plan, destination_for_kind
from domain.manifests import parse_source_manifest
from domain.validation import (
    STARTER_SKILL_SCOPE_CEILING,
    validate_skill_scope_ceiling,
)

from tests._support.node_manifests import make_release

pytestmark = pytest.mark.usefixtures("templates_backend")

_REPO_ROOT = Path(__file__).resolve().parents[4]
_PACK_DIR = _REPO_ROOT / "extensions" / "templates"

TENANT = "t-1"
SYSTEM = "SYSTEM"


def _pack_manifest() -> dict:
    return yaml.safe_load(
        (_PACK_DIR / "packages/starter-skill-pack/1.0.0/manifest.yaml").read_text()
    )


def _skill_bodies() -> dict[str, dict]:
    return {
        ref: json.loads((_PACK_DIR / f"resources/skills/{ref}/1.0.0/body.json").read_text())
        for ref in ("skill-asset-triage", "skill-collection-brief")
    }


class TestSkillsAreAFirstClassImportKind:
    def test_skill_kind_routes_to_the_agents_skills_destination(self) -> None:
        assert destination_for_kind("skill") == "skills"

    def test_the_destination_spec_registers_through_the_agents_registry(self) -> None:
        """AC: skills register into the Agents skills registry — that service owns
        the route, so the spec points at it. Under the agents API a skill is created,
        its first `SkillVersion` is published, and that version is made the default:
        a create→publish→activate sequence, not a single bare registration."""
        from infra.destinations import DESTINATION_SPECS

        spec = DESTINATION_SPECS["skills"]
        assert spec.create_path == "/agents/skills"
        assert spec.seed_path == "/agents/skills/{runtime_id}/versions"
        assert spec.activate_path == "/agents/skills/{runtime_id}"
        assert spec.activate_method == "PATCH"
        assert spec.activate_version_field == "defaultVersion"
        assert spec.delete_path == "/agents/skills/{runtime_id}"
        assert "skillId" in spec.id_fields


class TestScopeCeilingAtPublish:
    def test_shipped_starter_skills_are_within_the_ceiling(self) -> None:
        for ref, body in _skill_bodies().items():
            validate_skill_scope_ceiling(body, ref=ref)  # must not raise
            # And they land ENABLED — the single documented exception.
            assert body["enabled"] is True

    def test_a_skill_exceeding_the_ceiling_is_refused_at_publish(self, templates_backend) -> None:
        from infra.artifact_store import S3ArtifactStore
        from infra.publisher import Publisher

        manifest = parse_source_manifest(
            {
                "api_version": "medialake.templates/v1",
                "kind": "StandaloneResource",
                "metadata": {
                    "standalone_resource_id": "skill-overreach",
                    "name": "Overreach",
                    "kind": "skill",
                },
                "spec": {
                    "declared_version": "1.0.0",
                    "body": {"content_type": "application/json", "path": "body.json"},
                    "variables": [],
                },
            }
        )
        body = json.dumps(
            {
                "name": "Overreach",
                "enabled": True,
                "requiredScopes": ["assets:read", "assets:delete", "tenants:admin"],
            }
        ).encode()

        publisher = Publisher(
            deps.repo(),
            S3ArtifactStore(os.environ["TEMPLATES_ARTIFACTS_BUCKET"]),
            type("S", (), {"upsert": staticmethod(lambda doc: None)})(),
            event_publisher=lambda event: None,
        )
        with pytest.raises(InvalidManifestError, match="provisioning ceiling") as exc:
            publisher.publish_standalone_resource(manifest, body, release=make_release())
        assert "assets:delete" in str(exc.value)
        assert "tenants:admin" in str(exc.value)
        # Refused rather than partially applied: nothing published at all.
        assert deps.repo().get_standalone_release("skill-overreach", "1.0.0") is None

    def test_the_refusal_is_all_or_nothing_for_the_pack(self, templates_backend) -> None:
        """A pack referencing an unpublishable skill cannot itself publish.

        The per-skill refusal makes the pack's failure structural: the reference
        cannot resolve (TEMPLATE-008), so no tenant can ever receive three of four
        skills. There is no partial-application state to guard against.
        """
        from domain.errors import MissingReferencedResourceError
        from domain.validation import validate_package_manifest

        pack = parse_source_manifest(_pack_manifest())
        with pytest.raises(MissingReferencedResourceError):
            validate_package_manifest(pack, {"skill-asset-triage": {"1.0.0"}})

    def test_the_ceiling_matches_the_agents_services_own(self) -> None:
        """The two ceilings are a deliberate duplication (separate Lambda
        packages) held identical by this test — a scope admitted at publish but
        refused at registration would fail every hydration, at deploy."""
        agents_module_path = (
            _REPO_ROOT / "backend" / "src" / "agents" / "domain" / "skill_provisioning.py"
        )
        spec = importlib.util.spec_from_file_location(
            "agents_skill_provisioning", agents_module_path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.PROVISIONING_SCOPE_CEILING == STARTER_SKILL_SCOPE_CEILING

    def test_agents_side_helper_reports_the_excess(self) -> None:
        agents_module_path = (
            _REPO_ROOT / "backend" / "src" / "agents" / "domain" / "skill_provisioning.py"
        )
        spec = importlib.util.spec_from_file_location(
            "agents_skill_provisioning_2", agents_module_path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.scope_ceiling_excess(["assets:read"]) == []
        assert module.scope_ceiling_excess(["assets:read", "tenants:admin"]) == ["tenants:admin"]


class TestPackImportsThroughTheEngine:
    def _seed_pack(self) -> None:
        """Publish the real shipped pack through the real publisher."""
        from infra.artifact_store import S3ArtifactStore
        from infra.publisher import Publisher

        publisher = Publisher(
            deps.repo(),
            S3ArtifactStore(os.environ["TEMPLATES_ARTIFACTS_BUCKET"]),
            type("S", (), {"upsert": staticmethod(lambda doc: None)})(),
            event_publisher=lambda event: None,
        )
        for ref, body in _skill_bodies().items():
            manifest = parse_source_manifest(
                yaml.safe_load(
                    (_PACK_DIR / f"resources/skills/{ref}/1.0.0/manifest.yaml").read_text()
                )
            )
            publisher.publish_standalone_resource(
                manifest, json.dumps(body).encode(), release=make_release()
            )
        publisher.publish_package(
            parse_source_manifest(_pack_manifest()),
            version="1.0.0",
            available_resources={
                "skill-asset-triage": {"1.0.0"},
                "skill-collection-brief": {"1.0.0"},
            },
            release=make_release(),
        )

    def test_hydrating_the_pack_submits_an_ordinary_package_import(
        self, invoke, claims, monkeypatch
    ) -> None:
        """Tenant provisioning = the hydrate entry point with the pack as the
        entry — the same engine, the same job model, full lineage."""
        from infra import orchestrator

        self._seed_pack()
        started: list[dict] = []
        monkeypatch.setattr(
            orchestrator,
            "start_import",
            lambda *, tenant_id, job_id: started.append(job_id) or "arn:exec",
        )

        resp = invoke(
            "POST",
            "/templates/hydrate",
            body={
                "tenant_id": TENANT,
                "plane": "package",
                "entry_id": "starter-skill-pack",
                "version": "1.0.0",
            },
        )
        assert resp["statusCode"] == 202, resp["body"]
        data = resp["body"]["data"]
        job_id = data["job"]["jobId"]
        assert started == [job_id]

        job = deps.imports_repo().get_job(TENANT, job_id)
        assert job.system_actor is True
        # Both skills are planned rows — full per-resource lineage will hang off
        # exactly these logical ids when the machine runs.
        assert set(job.resource_states) == {"skill.asset_triage", "skill.collection_brief"}
        plan_resources = {
            row["resource_logical_id"]: row["destination"]
            for row in job.run_parameters.plan["resources"]
        }
        assert plan_resources == {
            "skill.asset_triage": "skills",
            "skill.collection_brief": "skills",
        }

    def test_the_pack_plans_clean_with_no_bindings_and_no_park(self) -> None:
        """The publish gate promised no-park; the planner agrees."""
        self._seed_pack()
        from infra.plan_loader import load_plan_source

        loaded = load_plan_source(
            deps.repo(),
            plane="package",
            entry_id="starter-skill-pack",
            version="1.0.0",
            tenant_id=TENANT,
        )
        plan = build_plan(loaded.source)
        assert plan.would_park is False
        assert plan.bindings == ()
        assert plan.missing_variables == ()

    def test_the_skill_bodies_carry_the_enablement_ask_to_the_destination(self) -> None:
        """Templates delivers `enabled: true`; Agents decides. The body IS the
        registration payload, so the exception is visible in the shipped content
        rather than hardcoded in any engine path."""
        for body in _skill_bodies().values():
            assert body["enabled"] is True
            assert set(body["requiredScopes"]) <= STARTER_SKILL_SCOPE_CEILING

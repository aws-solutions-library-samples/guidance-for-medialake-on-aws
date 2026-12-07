"""The pipeline-basics-learning-pack publishes and plans through the real engine.

The pack is what the user guide imports in chapter 2 and points at in chapters 5
and 7, so the lesson must not silently break: every resource publishes through the
real publisher, the package resolves each ``~1.0.0`` range against them, and the
package's import plan is complete. The two chaining lessons that need another
pipeline's id, which no template can default, ship as standalone resources whose
plans park on exactly that id until it is supplied.

"""

from __future__ import annotations

import json
import os
from pathlib import Path

import deps
import pytest
import yaml
from domain.import_plan import build_plan
from domain.manifests import parse_source_manifest

from tests._support.node_manifests import make_release

pytestmark = pytest.mark.usefixtures("templates_backend")

_REPO_ROOT = Path(__file__).resolve().parents[4]
_TEMPLATES = _REPO_ROOT / "extensions" / "templates"
PACK_ID = "pipeline-basics-learning-pack"
#: What the package carries, in its manifest's order.
PACK_PIPELINES = (
    "learn-first-pipeline",
    "learn-chain-by-artifact",
    "learn-sub-workflow-child",
    "learn-general-purpose-nodes",
)
#: The second pass of chapter 7: each needs the id of a pipeline the pack creates.
STANDALONE_ID_VARIABLE = {
    "learn-chain-by-event": "source_pipeline_id",
    "learn-sub-workflow-parent": "child_pipeline_id",
}
PIPELINES = (*PACK_PIPELINES, *STANDALONE_ID_VARIABLE)
TENANT = "t-learn"


def _publisher():
    from infra.artifact_store import S3ArtifactStore
    from infra.publisher import Publisher

    return Publisher(
        deps.repo(),
        S3ArtifactStore(os.environ["TEMPLATES_ARTIFACTS_BUCKET"]),
        type("S", (), {"upsert": staticmethod(lambda doc: None)})(),
        event_publisher=lambda event: None,
    )


def _seed_pack() -> None:
    publisher = _publisher()
    for pid in PIPELINES:
        d = _TEMPLATES / "resources" / "pipelines" / pid / "1.0.0"
        manifest = parse_source_manifest(yaml.safe_load((d / "manifest.yaml").read_text()))
        publisher.publish_standalone_resource(
            manifest, (d / "body.json").read_bytes(), release=make_release()
        )
    pack = parse_source_manifest(
        yaml.safe_load((_TEMPLATES / "packages" / PACK_ID / "1.0.0" / "manifest.yaml").read_text())
    )
    publisher.publish_package(
        pack,
        version="1.0.0",
        available_resources={pid: {"1.0.0"} for pid in PACK_PIPELINES},
        release=make_release(),
    )


class TestTheLearningPackShips:
    def test_every_pipeline_publishes_and_the_package_resolves_them(self) -> None:
        _seed_pack()
        release = deps.repo().get_package_release(PACK_ID, "1.0.0")
        assert release is not None
        resolved = {r.resource_logical_id: r.resource_version for r in release.resolved_resources}
        assert resolved == {pid.replace("-", "_"): "1.0.0" for pid in PACK_PIPELINES}
        for pid in STANDALONE_ID_VARIABLE:
            assert deps.repo().get_standalone_release(pid, "1.0.0") is not None, pid

    def test_the_package_plan_is_complete(self) -> None:
        """Nothing to bind and nothing to supply: the pack imports in one pass."""
        _seed_pack()
        from infra.plan_loader import load_plan_source

        loaded = load_plan_source(
            deps.repo(), plane="package", entry_id=PACK_ID, version="1.0.0", tenant_id=TENANT
        )
        plan = build_plan(loaded.source)
        assert plan.bindings == ()  # no integrations to resolve
        assert plan.missing_variables == ()
        assert plan.would_park is False

    @pytest.mark.parametrize(("entry_id", "variable"), sorted(STANDALONE_ID_VARIABLE.items()))
    def test_a_chaining_lesson_parks_only_on_its_pipeline_id(
        self, entry_id: str, variable: str
    ) -> None:
        """Chain-by-event and sub-workflow-parent need another pipeline's id — the lesson."""
        _seed_pack()
        from infra.plan_loader import load_plan_source

        loaded = load_plan_source(
            deps.repo(), plane="resource", entry_id=entry_id, version="1.0.0", tenant_id=TENANT
        )
        plan = build_plan(loaded.source)
        assert plan.bindings == ()
        assert set(plan.missing_variables) == {variable}
        assert plan.would_park is True

    @pytest.mark.parametrize(("entry_id", "variable"), sorted(STANDALONE_ID_VARIABLE.items()))
    def test_supplying_the_id_makes_the_plan_complete(self, entry_id: str, variable: str) -> None:
        _seed_pack()
        from infra.plan_loader import load_plan_source

        loaded = load_plan_source(
            deps.repo(), plane="resource", entry_id=entry_id, version="1.0.0", tenant_id=TENANT
        )
        plan = build_plan(loaded.source, supplied_variables={variable: "pipe-upstream"})
        assert plan.missing_variables == ()
        assert plan.would_park is False

    def test_the_guide_examples_are_in_shipped_bodies(self) -> None:
        """Chapter 5's worked examples are lifted from these bodies; keep them there."""

        def body(pid: str) -> str:
            return (
                _TEMPLATES / "resources" / "pipelines" / pid / "1.0.0" / "body.json"
            ).read_text()

        assert "${wait_seconds}" in body("learn-first-pipeline")  # template variable
        blocks = body("learn-blocks")
        assert "{{nodes.manual_trigger.output.asset_id}}" in blocks  # runtime, by alias
        assert "{{nodes.presign.output.uri}}" in blocks
        # `prev` is retired (refused at save), so no learning body may teach it.
        for pid in PIPELINES:
            assert "{{prev." not in body(pid), pid

    def test_cheap_by_construction(self) -> None:
        """No MediaConvert, no model calls, no external integrations in any learning body."""
        expensive = {
            "mediaconvert-submit",
            "analyze-image",
            "analyze-text",
            "transcribe-audio",
            "generate-embeddings",
            "external-sfn-step",
        }
        for pid in PIPELINES:
            body = json.loads(
                (_TEMPLATES / "resources" / "pipelines" / pid / "1.0.0" / "body.json").read_text()
            )
            types = {n["nodeType"] for n in body["nodes"]}
            assert types.isdisjoint(expensive), (pid, types & expensive)


def test_the_pack_asks_for_nothing_it_cannot_be_given() -> None:
    """A required variable must be answerable when the import is submitted.

    The pack's two chaining examples each need the id of a pipeline the same import
    creates. A job parked on a missing variable cannot be resumed with one — the
    bindings route answers integration requirements, not variables — so keeping those
    two in the package made the whole pack park with nothing created. They ship as
    standalone resources and the guide walks the second pass.
    """
    import re
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3].parent / "extensions" / "templates"

    def newest(p: Path) -> Path:
        return max(
            (d for d in p.iterdir() if d.is_dir() and re.match(r"^\d+\.\d+\.\d+$", d.name)),
            key=lambda d: tuple(int(x) for x in d.name.split(".")),
        )

    pack = yaml.safe_load(
        (newest(root / "packages" / "pipeline-basics-learning-pack") / "manifest.yaml").read_text()
    )
    refs = [r["resource_ref"] for r in pack["spec"]["resources"]]
    for ref in refs:
        manifest = yaml.safe_load(
            (newest(root / "resources" / "pipelines" / ref) / "manifest.yaml").read_text()
        )
        required = [
            v["name"]
            for v in (manifest["spec"].get("variables") or [])
            if v.get("required") and v.get("default") is None
        ]
        assert required == [], (
            f"{ref} in the pack requires {required}, which an import cannot answer"
        )
    # and the two that do need an id are still shipped, just not in the package
    for ref in ("learn-chain-by-event", "learn-sub-workflow-parent"):
        assert ref not in refs
        assert (root / "resources" / "pipelines" / ref).is_dir()

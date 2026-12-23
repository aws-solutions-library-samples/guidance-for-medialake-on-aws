"""The hydrated set is derived from the manifests (R6).

Pins the derivation to the state the hand-maintained tuples encoded on the day
they were deleted (11 pipelines, 1 prompt-bearing pipeline, 1 starter pack, 2
entity views), so a manifest edit that changes what a deployment hydrates shows
up here as a deliberate diff rather than a silent drift.

"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from hydration import (
    HydrationDerivationError,
    agent_source_relpath,
    derive_hydrated_set,
    latest_agent_version,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

#: What a fresh deployment hydrates: the pipelines whose manifests set the platform and
#: auto-hydrate flags, at their latest shipped version.
HYDRATED_PIPELINES = {
    ("aws-transcribe-pipeline", "1.0.0"),
    ("default-audio-pipeline", "1.0.0"),
    ("default-blend-pipeline", "1.0.0"),
    ("default-document-pipeline", "1.0.0"),
    ("default-image-pipeline", "1.0.0"),
    ("default-model-pipeline", "1.0.0"),
    ("default-office-pipeline", "1.0.0"),
    ("default-subtitle-pipeline", "1.0.0"),
    ("default-text-pipeline", "1.0.0"),
    # 1.1.0 adds the ProRes mezzanine route for video MediaConvert cannot read;
    # 1.0.0 stays shipped, but a fresh deployment hydrates the latest.
    ("default-video-pipeline", "1.1.0"),
    # First-part intake: transcodes a multipart upload while it arrives. It starts only on
    # Object Ingest Started from a partIngest connector, so it is idle everywhere else.
    ("streaming-video-pipeline", "1.0.0"),
    # Social reframing from the Asset Bin and the batch
    # download that zips what a Bin action produced (selecting on produced proxy/reframe, so
    # it is safe everywhere). The collection-driven variant is NOT platform-hydrated: it
    # needs a collection id.
    ("social-reframe-pipeline", "1.0.0"),
    ("batch-download-pipeline", "1.0.0"),
    # Smart crop drafts crop plans with Elemental Inference from the Bin or
    # Reframe mode. Bindings-free and default-only, so safe on every deployment.
    ("smart-crop-analyze-pipeline", "1.0.0"),
}


class TestDerivationPinsTheHydratedSet:
    def test_pipelines(self) -> None:
        assert set(derive_hydrated_set(REPO_ROOT).pipelines) == HYDRATED_PIPELINES

    def test_prompts(self) -> None:
        # Prompts are standalone resources (kind: prompt) since main's
        # f4699ff57. The only hydrated one, image-topic-summary, left with the
        # agent-topic-extraction pipeline that bound it.
        assert set(derive_hydrated_set(REPO_ROOT).prompts) == set()

    def test_starter_packs(self) -> None:
        assert set(derive_hydrated_set(REPO_ROOT).starter_packs) == {
            ("starter-skill-pack", "1.0.0")
        }

    def test_entity_views(self) -> None:
        assert set(derive_hydrated_set(REPO_ROOT).entity_views) == {
            # 1.1.0 binds the participant link's `role` field (has-participant 2.0.0).
            ("person-entity-view", "1.1.0"),
            ("location-entity-view", "1.1.0"),
            ("narrative-location-entity-view", "1.0.0"),
            ("character-entity-view", "1.0.0"),
            ("production-location-entity-view", "1.0.0"),
        }

    def test_nothing_selected_is_unrouted(self) -> None:
        assert derive_hydrated_set(REPO_ROOT).unrouted == ()


def _write(root: Path, rel: str, doc: dict) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(doc))


def _pipeline(entry_id: str, version: str, *, auto: bool, platform: bool) -> dict:
    return {
        "api_version": "medialake.templates/v1",
        "kind": "StandaloneResource",
        "metadata": {"standalone_resource_id": entry_id, "name": entry_id, "kind": "pipeline"},
        "spec": {
            "declared_version": version,
            "body": {"content_type": "application/json", "path": "body.json"},
            "hydration": {"auto": auto, "platform": platform},
        },
    }


class TestDerivationRules:
    def test_highest_platform_version_wins(self, tmp_path: Path) -> None:
        base = "extensions/templates/resources/pipelines/p"
        _write(
            tmp_path,
            f"{base}/1.0.0/manifest.yaml",
            _pipeline("p", "1.0.0", auto=True, platform=True),
        )
        _write(
            tmp_path,
            f"{base}/1.2.0/manifest.yaml",
            _pipeline("p", "1.2.0", auto=True, platform=True),
        )
        _write(
            tmp_path,
            f"{base}/1.10.0/manifest.yaml",
            _pipeline("p", "1.10.0", auto=True, platform=True),
        )
        assert derive_hydrated_set(tmp_path).pipelines == (("p", "1.10.0"),)

    def test_a_newer_fit_but_unselected_version_does_not_move_the_pin(self, tmp_path: Path) -> None:
        base = "extensions/templates/resources/pipelines/p"
        _write(
            tmp_path,
            f"{base}/1.0.0/manifest.yaml",
            _pipeline("p", "1.0.0", auto=True, platform=True),
        )
        _write(
            tmp_path,
            f"{base}/2.0.0/manifest.yaml",
            _pipeline("p", "2.0.0", auto=True, platform=False),
        )
        assert derive_hydrated_set(tmp_path).pipelines == (("p", "1.0.0"),)

    def test_selected_requires_fit(self, tmp_path: Path) -> None:
        base = "extensions/templates/resources/pipelines/p"
        _write(
            tmp_path,
            f"{base}/1.0.0/manifest.yaml",
            _pipeline("p", "1.0.0", auto=False, platform=True),
        )
        with pytest.raises(HydrationDerivationError, match="platform: true without hydration.auto"):
            derive_hydrated_set(tmp_path)

    def test_prompt_resource_routes_to_prompts(self, tmp_path: Path) -> None:
        doc = _pipeline("p", "1.0.0", auto=True, platform=True)
        doc["metadata"]["kind"] = "prompt"
        _write(tmp_path, "extensions/templates/resources/prompts/p/1.0.0/manifest.yaml", doc)
        derived = derive_hydrated_set(tmp_path)
        assert derived.prompts == (("p", "1.0.0"),)
        assert derived.pipelines == ()

    def test_an_unmaintained_entry_cannot_be_selected(self, tmp_path: Path) -> None:
        """The catalog never publishes an unmaintained entry, so hydrating one would
        import something the deployment does not hold."""
        base = "extensions/templates/resources/pipelines/p"
        _write(
            tmp_path,
            f"{base}/1.0.0/manifest.yaml",
            _pipeline("p", "1.0.0", auto=True, platform=True),
        )
        (tmp_path / "extensions/templates/unmaintained.yaml").write_text(
            yaml.safe_dump({"packages": {}, "resources": {"p": "pipeline"}})
        )
        with pytest.raises(HydrationDerivationError, match="unmaintained.yaml"):
            derive_hydrated_set(tmp_path)

    def test_an_unmaintained_entry_that_is_not_selected_is_fine(self, tmp_path: Path) -> None:
        base = "extensions/templates/resources/pipelines/p"
        _write(
            tmp_path,
            f"{base}/1.0.0/manifest.yaml",
            _pipeline("p", "1.0.0", auto=True, platform=False),
        )
        (tmp_path / "extensions/templates/unmaintained.yaml").write_text(
            yaml.safe_dump({"packages": {}, "resources": {"p": "pipeline"}})
        )
        assert derive_hydrated_set(tmp_path).pipelines == ()


class TestAgentVersionDerivation:
    def test_shipped_interface_agent_is_the_highest_version_dir(self) -> None:
        assert latest_agent_version("interface-agent", REPO_ROOT) == "1.1.0"
        assert (
            agent_source_relpath("interface-agent", REPO_ROOT)
            == "extensions/agents/interface-agent/1.1.0"
        )

    def test_no_v_prefix_dirs_remain(self) -> None:
        for p in (REPO_ROOT / "extensions" / "agents").glob("*/v[0-9]*"):
            pytest.fail(f"version directory with v prefix: {p}")


class TestAgentVersionDirectories:
    def test_only_bare_semver_directories_are_versions(self, tmp_path: Path) -> None:
        """A stray `1.2.0-wip/` or `1.1.1.bak/` beside real versions must not ship."""
        from hydration import agent_versions, latest_agent_version

        agent = tmp_path / "extensions" / "agents" / "interface-agent"
        for name in ("1.1.1", "1.2.0", "1.2.0-wip", "1.1.1.bak", "2.0.0-rc.1", "notes"):
            (agent / name).mkdir(parents=True)
        assert agent_versions("interface-agent", tmp_path) == ("1.1.1", "1.2.0")
        assert latest_agent_version("interface-agent", tmp_path) == "1.2.0"

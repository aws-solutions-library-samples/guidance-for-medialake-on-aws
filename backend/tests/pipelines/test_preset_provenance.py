"""Preset provenance on NodeConfig.

Proves the provenance fields (``source_preset_id``/``version``/
``revision``/``origin``) are:

1. Additive and optional — legacy NodeConfig payloads (no provenance)
   hydrate unchanged; provenance round-trips through model_dump.
2. Provenance ONLY — two pipelines identical except for provenance
   fields produce identical generated ASL and identical step config
   digests (deploy/validation/digest/execution ignore them entirely).

"""

from __future__ import annotations

import json

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from domain.step_reuse import compute_config_digest
from domain.template_bundling import (
    ConfigSnapshot,
    PresetProvenance,
    snapshot_node_config,
)
from infra.sfn_generator import SfnDefinitionGenerator


def _node(instance_id: str, alias: str, *, provenance: dict | None = None) -> NodeConfig:
    kwargs: dict = {
        "instance_id": instance_id,
        "node_type": "test-node",
        "alias": alias,
        "category": NodeCategory.MEDIA_PROCESSING,
        "execution_pattern": ExecutionPattern.LAMBDA,
        "configuration": {"quality": 7, "codec": "H264"},
    }
    if provenance:
        kwargs.update(provenance)
    return NodeConfig(**kwargs)


_PROVENANCE = {
    "source_preset_id": "archive-4k-hevc",
    "source_preset_version": "1.0.0",
    "source_preset_origin": "system",
}

_TENANT_PROVENANCE = {
    "source_preset_id": "my-preset",
    "source_preset_revision": 3,
    "source_preset_origin": "tenant",
}


class TestAdditiveFields:
    def test_legacy_payload_hydrates_without_provenance(self):
        """Existing stored definitions (no provenance keys) need no migration."""
        legacy = {
            "instance_id": "n_001",
            "node_type": "test-node",
            "alias": "transcode",
            "category": "media_processing",
            "execution_pattern": "lambda",
            "configuration": {"quality": 7},
        }
        node = NodeConfig.model_validate(legacy)
        assert node.source_preset_id is None
        assert node.source_preset_version is None
        assert node.source_preset_revision is None
        assert node.source_preset_origin is None

    def test_provenance_round_trips(self):
        node = _node("n_001", "transcode", provenance=_PROVENANCE)
        dumped = node.model_dump(mode="json")
        assert dumped["source_preset_id"] == "archive-4k-hevc"
        assert dumped["source_preset_version"] == "1.0.0"
        assert dumped["source_preset_origin"] == "system"
        rehydrated = NodeConfig.model_validate(dumped)
        assert rehydrated.source_preset_id == "archive-4k-hevc"

    def test_tenant_revision_provenance(self):
        node = _node("n_001", "transcode", provenance=_TENANT_PROVENANCE)
        assert node.source_preset_revision == 3
        assert node.source_preset_version is None


class TestProvenanceIsInert:
    """AR-P2-1: two pipelines identical except for provenance fields
    produce identical generated ASL and identical step digests."""

    def _pipeline(self, provenance: dict | None):
        nodes = [
            _node("n_001", "step_a", provenance=provenance),
            _node("n_002", "step_b"),
        ]
        edges = [
            EdgeConfig(
                id="e1",
                source="n_001",
                source_handle="out",
                target="n_002",
                target_handle="in",
                data_type="any",
            )
        ]
        return nodes, edges

    def test_identical_asl(self):
        gen = SfnDefinitionGenerator()
        nodes_plain, edges = self._pipeline(None)
        nodes_prov, _ = self._pipeline(_PROVENANCE)

        asl_plain = gen.generate(nodes_plain, edges, PipelineSettings())
        asl_prov = gen.generate(nodes_prov, edges, PipelineSettings())

        assert json.dumps(asl_plain, sort_keys=True) == json.dumps(asl_prov, sort_keys=True)

    def test_identical_step_config_digest(self):
        node_plain = _node("n_001", "step_a")
        node_prov = _node("n_001", "step_a", provenance=_PROVENANCE)

        # The step digest is computed from the resolved configuration —
        # provenance never participates.
        assert compute_config_digest(node_plain.configuration) == compute_config_digest(
            node_prov.configuration
        )


class TestTemplateBundlingModel:
    """Snapshot + reference: the bundle stores the exact
    node_version, the configuration snapshot, and the preset_provenance
    block — never a live dependency."""

    def test_snapshot_from_node_config(self):
        node = _node("n_001", "step_a", provenance=_PROVENANCE)
        snap = snapshot_node_config(
            instance_id=node.instance_id,
            node_type=node.node_type,
            node_version="2.0.0",
            configuration=node.configuration,
            source_preset_id=node.source_preset_id,
            source_preset_version=node.source_preset_version,
            source_preset_revision=node.source_preset_revision,
            source_preset_origin=node.source_preset_origin,
            target_node_version="2.0.0",
        )
        assert isinstance(snap, ConfigSnapshot)
        assert snap.node_version == "2.0.0"
        assert snap.configuration == {"quality": 7, "codec": "H264"}
        # Deep copy — later pipeline edits never mutate the snapshot
        node.configuration["quality"] = 1
        assert snap.configuration["quality"] == 7

        block = snap.provenance.to_bundle_block()
        assert block == {
            "preset_id": "archive-4k-hevc",
            "origin": "system",
            "preset_version": "1.0.0",
            "target_node_version": "2.0.0",
        }

    def test_no_provenance_no_block(self):
        assert PresetProvenance().to_bundle_block() is None
        assert PresetProvenance().is_present is False

    def test_import_round_trip_carries_provenance(self):
        """The two dataclasses are field-compatible.

        Deliberately narrow: this asserts the SHAPES line up, nothing about the real
        chain. Every hop where provenance can actually be lost — the export's
        camelize pass, the templates import reduction, ``NodeConfigRequest``'s
        ``extra="forbid"``, ``_to_domain_nodes`` — is covered by
        ``test_preset_provenance_cross_layer.py`` (and, for the reduction itself,
        ``tests/templates/domain/test_body_render.py``, which runs in the process
        that can import it).
        """
        snap = snapshot_node_config(
            instance_id="n_001",
            node_type="test-node",
            node_version="2.0.0",
            configuration={"quality": 7, "codec": "H264"},
            source_preset_id="archive-4k-hevc",
            source_preset_version="1.0.0",
            source_preset_origin="system",
        )
        # import == instantiate: build the NodeConfig purely from the bundle
        imported = NodeConfig(
            instance_id=snap.instance_id,
            node_type=snap.node_type,
            alias="step_a",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration=snap.configuration,
            version=snap.node_version,
            source_preset_id=snap.provenance.source_preset_id,
            source_preset_version=snap.provenance.source_preset_version,
            source_preset_revision=snap.provenance.source_preset_revision,
            source_preset_origin=snap.provenance.source_preset_origin,
        )
        assert imported.configuration == {"quality": 7, "codec": "H264"}
        assert imported.source_preset_id == "archive-4k-hevc"
        assert imported.source_preset_origin == "system"
        # And the config digest matches the source instance exactly
        assert compute_config_digest(imported.configuration) == compute_config_digest(
            {"quality": 7, "codec": "H264"}
        )

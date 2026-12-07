"""Cross-layer preset provenance: export → template body → import.

``test_preset_provenance.py::test_import_round_trip_carries_provenance`` calls
``snapshot_node_config`` directly and then hand-builds a ``NodeConfig`` from the
snapshot. It proves the two dataclasses are field-compatible and nothing else — no
export route, no ``shape_for_destination``, no ``NodeConfigRequest``. Every hop
where provenance can actually be lost is between those two points.

This drives the real chain:

    live pipeline
      → GET /pipelines/{id}/export        (camelizes, emits preset_lineage)
      → the templates import reduction    (shape_for_destination, pipelines branch)
      → NodeConfigRequest                 (BaseRequest, extra="forbid")
      → _to_domain_nodes                  (the only NodeConfig constructor)

and asserts the configuration and all four ``source_preset_*`` fields survive into
a tenant that has never seen the source preset.

The hop that makes this worth a test rather than an assumption: the import
reduction keeps only ``nodes``/``edges``/``settings`` and copies each node dict
WHOLESALE — it does not filter within a node. Provenance survives because of that,
not because anything declares it should. And ``NodeConfigRequest`` forbids extra
keys, so the moment a per-node lineage block is added to the export the import
starts failing with a 422. Both directions are pinned below.

"""

from __future__ import annotations

import pathlib
import re
from typing import Any

import pytest
from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
    PipelineSettings,
)
from domain.step_reuse import compute_config_digest
from pydantic import ValidationError

from shared_utilities import to_camel_case_dict

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_BODY_RENDER = _REPO_ROOT / "backend/src/templates/domain/body_render.py"

#: Top-level keys of a pipeline body that the templates import reduction forwards.
#:
#: A MIRROR of ``templates.domain.body_render.shape_for_destination``'s pipelines
#: branch, not a call to it. The real function cannot be imported here: this suite
#: runs in the pipelines process where ``domain`` is bound to the PIPELINES domain
#: package, and ``body_render`` does ``from domain.bindings import ...`` — which is
#: the same flat-import collision that makes CI run one process per backend domain.
#:
#: A mirror is only safe if it cannot drift, so ``test_the_mirror_matches_the_real
#: _reduction`` below reads the templates source and fails if the real whitelist
#: changes. The executed half of this hop lives in the templates suite
#: (``tests/templates/domain/test_body_render.py``), where the import works.
_IMPORT_FORWARDED_KEYS = ("nodes", "edges", "settings")


# ---------------------------------------------------------------------------
# Fixtures — the authoring tenant's pipeline
# ---------------------------------------------------------------------------

_SYSTEM_PROVENANCE = {
    "source_preset_id": "archive-4k-hevc",
    "source_preset_version": "1.0.0",
    "source_preset_origin": "system",
}

_TENANT_PROVENANCE = {
    "source_preset_id": "my-proxy",
    "source_preset_revision": 3,
    "source_preset_origin": "tenant",
}

_CONFIG = {"quality": 7, "codec": "H264", "outputs": [{"width": 1280}]}


def _node(instance_id: str, alias: str, *, provenance: dict | None = None) -> NodeConfig:
    kwargs: dict[str, Any] = {
        "instance_id": instance_id,
        "node_type": "mediaconvert-submit",
        "alias": alias,
        "category": NodeCategory.MEDIA_PROCESSING,
        "execution_pattern": ExecutionPattern.LAMBDA,
        "configuration": dict(_CONFIG),
        "version": "2.2.0",
    }
    if provenance:
        kwargs.update(provenance)
    return NodeConfig(**kwargs)


class _FakePipeline:
    """The shape the export route reads off a repository record."""

    def __init__(self, nodes: list[NodeConfig]) -> None:
        self.name = "Archive ladder"
        self.description = "Nightly archive"
        self.configuration = PipelineConfiguration(
            nodes=nodes, edges=[], settings=PipelineSettings()
        )
        self.current_version = 4
        self.created_at = "2026-01-01T00:00:00Z"
        self.updated_at = "2026-02-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Hop 1 — export
# ---------------------------------------------------------------------------


def _export(pipeline: _FakePipeline) -> dict[str, Any]:
    """Reproduce the export route's payload assembly.

    The route body itself needs a repository, an authorizer and a request context;
    what is under test is the payload it builds, so the two pieces that shape it are
    called directly: the camelizing dump and the lineage projection.
    """
    from pipelines.api.routes.export_pipeline import _preset_lineage

    payload: dict[str, Any] = {
        "name": pipeline.name,
        "description": pipeline.description,
        "configuration": to_camel_case_dict(
            pipeline.configuration.model_dump(mode="json"),
            preserve_keys=frozenset({"configuration"}),
        ),
        "current_version": pipeline.current_version,
    }
    lineage = _preset_lineage(pipeline)
    if lineage:
        payload["preset_lineage"] = lineage
    return payload


# ---------------------------------------------------------------------------
# Hop 2 — the templates import reduction
# ---------------------------------------------------------------------------


def _shape_for_import(exported: dict[str, Any]) -> dict[str, Any]:
    """Reduce the exported body the way the templates import does.

    Note what this reproduces and why it matters: the reduction filters TOP-LEVEL
    keys and copies each node dict wholesale. It does not look inside a node, which
    is the only reason node-level provenance survives at all.
    """
    resolved = exported["configuration"]
    configuration = {key: resolved[key] for key in _IMPORT_FORWARDED_KEYS if key in resolved}
    return {
        "name": "Archive ladder (imported)",
        "description": "Imported from tpl-archive@1.0.0",
        "configuration": configuration,
        "templateId": "tpl-archive",
        "templateVersion": "1.0.0",
    }


# ---------------------------------------------------------------------------
# Hop 3/4 — the pipelines create route's request model and converter
# ---------------------------------------------------------------------------


def _import_nodes(shaped: dict[str, Any]) -> list[NodeConfig]:
    """Validate the shaped body as the create route does, then build NodeConfigs."""
    from pipelines.api.routes.create_pipeline import NodeConfigRequest, _to_domain_nodes

    requests = [NodeConfigRequest.model_validate(node) for node in shaped["configuration"]["nodes"]]
    return _to_domain_nodes(requests)


def _round_trip(nodes: list[NodeConfig]) -> list[NodeConfig]:
    return _import_nodes(_shape_for_import(_export(_FakePipeline(nodes))))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestProvenanceSurvivesTheWholeChain:
    def test_system_preset_provenance_lands_on_the_imported_node(self):
        imported = _round_trip([_node("n_001", "transcode", provenance=_SYSTEM_PROVENANCE)])

        assert len(imported) == 1
        node = imported[0]
        assert node.source_preset_id == "archive-4k-hevc"
        assert node.source_preset_version == "1.0.0"
        assert node.source_preset_origin == "system"
        # The importing tenant has never seen this preset and takes no dependency on
        # it — snapshot + reference.
        assert node.source_preset_revision is None

    def test_tenant_preset_revision_survives(self):
        # The tenant plane carries a revision counter instead of a SemVer; a chain
        # that only forwarded `source_preset_version` would silently drop it.
        imported = _round_trip([_node("n_001", "proxy", provenance=_TENANT_PROVENANCE)])

        assert imported[0].source_preset_revision == 3
        assert imported[0].source_preset_origin == "tenant"
        assert imported[0].source_preset_version is None

    def test_the_configuration_is_byte_identical_after_the_round_trip(self):
        imported = _round_trip([_node("n_001", "transcode", provenance=_SYSTEM_PROVENANCE)])

        assert imported[0].configuration == _CONFIG
        # The digest is what step reuse and deploy compare on, so equality of the
        # dict is not enough — the nested list must survive the camelize pass too,
        # which is exactly what `preserve_keys={"configuration"}` is for.
        assert compute_config_digest(imported[0].configuration) == compute_config_digest(_CONFIG)

    def test_the_pinned_node_version_survives(self):
        # Without it the imported node is unpinned and the destination resolves the
        # node's LATEST, which may not be the version the config was authored for.
        imported = _round_trip([_node("n_001", "transcode", provenance=_SYSTEM_PROVENANCE)])
        assert imported[0].version == "2.2.0"

    def test_a_node_with_no_provenance_imports_cleanly(self):
        imported = _round_trip([_node("n_001", "plain")])

        assert imported[0].source_preset_id is None
        assert imported[0].configuration == _CONFIG

    def test_mixed_nodes_keep_their_own_provenance(self):
        imported = _round_trip(
            [
                _node("n_001", "transcode", provenance=_SYSTEM_PROVENANCE),
                _node("n_002", "proxy", provenance=_TENANT_PROVENANCE),
                _node("n_003", "plain"),
            ]
        )

        by_id = {n.instance_id: n for n in imported}
        assert by_id["n_001"].source_preset_origin == "system"
        assert by_id["n_002"].source_preset_origin == "tenant"
        assert by_id["n_003"].source_preset_id is None


class TestTheExportedLineageBlock:
    def test_lineage_is_recorded_beside_the_configuration(self):
        exported = _export(_FakePipeline([_node("n_001", "t", provenance=_SYSTEM_PROVENANCE)]))

        assert exported["preset_lineage"] == [
            {
                "preset_id": "archive-4k-hevc",
                "origin": "system",
                "preset_version": "1.0.0",
                "target_node_version": "2.2.0",
            }
        ]

    def test_a_tenant_preset_reports_its_revision_not_a_version(self):
        exported = _export(_FakePipeline([_node("n_001", "p", provenance=_TENANT_PROVENANCE)]))

        block = exported["preset_lineage"][0]
        assert block["preset_revision"] == 3
        assert "preset_version" not in block

    def test_repeated_use_of_one_preset_is_a_single_entry(self):
        # Lineage answers "which presets is this pipeline related to", not "how many
        # nodes used each" — otherwise a 12-node ladder from one preset lists it 12
        # times.
        exported = _export(
            _FakePipeline(
                [
                    _node("n_001", "a", provenance=_SYSTEM_PROVENANCE),
                    _node("n_002", "b", provenance=_SYSTEM_PROVENANCE),
                ]
            )
        )

        assert len(exported["preset_lineage"]) == 1

    def test_the_same_id_on_two_origins_stays_two_entries(self):
        # A tenant copy shares its id with the system preset it came from; collapsing
        # them would credit one preset's lineage to the other.
        exported = _export(
            _FakePipeline(
                [
                    _node("n_001", "a", provenance=_SYSTEM_PROVENANCE),
                    _node(
                        "n_002",
                        "b",
                        provenance={
                            "source_preset_id": "archive-4k-hevc",
                            "source_preset_revision": 1,
                            "source_preset_origin": "tenant",
                        },
                    ),
                ]
            )
        )

        assert len(exported["preset_lineage"]) == 2
        assert {b["origin"] for b in exported["preset_lineage"]} == {"system", "tenant"}

    def test_the_key_is_omitted_when_nothing_came_from_a_preset(self):
        exported = _export(_FakePipeline([_node("n_001", "plain")]))
        assert "preset_lineage" not in exported

    def test_lineage_is_stable_across_exports(self):
        # An export that reorders its own lineage is not diffable and its checksum
        # is meaningless.
        pipeline = _FakePipeline(
            [
                _node("n_002", "b", provenance=_TENANT_PROVENANCE),
                _node("n_001", "a", provenance=_SYSTEM_PROVENANCE),
            ]
        )
        assert _export(pipeline)["preset_lineage"] == _export(pipeline)["preset_lineage"]

    def test_lineage_does_not_reach_the_pipelines_api(self):
        """It is publish-time metadata, and the import reduction drops it."""
        exported = _export(_FakePipeline([_node("n_001", "t", provenance=_SYSTEM_PROVENANCE)]))
        shaped = _shape_for_import(exported)

        assert "preset_lineage" not in shaped
        assert "preset_lineage" not in shaped["configuration"]
        assert set(shaped["configuration"]) <= {"nodes", "edges", "settings"}

    def test_the_mirror_matches_the_real_reduction(self):
        """Keep the local mirror honest against the templates source.

        The reduction cannot be imported into this process (see the note on
        ``_IMPORT_FORWARDED_KEYS``), so the joint between the two halves of this
        cross-layer test is a source-level pin. If the templates branch starts
        forwarding a different key set, this fails here rather than silently
        invalidating every assertion above.
        """
        source = _BODY_RENDER.read_text()
        match = re.search(
            r"for key in \(([^)]*)\)\s*if key in resolved",
            source,
        )
        assert match, "the pipelines-branch whitelist is no longer a literal tuple — re-read it"
        forwarded = tuple(re.findall(r'"([a-z_]+)"', match.group(1)))
        assert forwarded == _IMPORT_FORWARDED_KEYS, (
            f"templates forwards {forwarded}, this test mirrors {_IMPORT_FORWARDED_KEYS}"
        )


class TestWhyLineageIsNotAPerNodeBlock:
    """The constraint that decided the placement, asserted so it cannot be lost.

    ``NodeConfigRequest`` is a ``BaseRequest`` with ``extra="forbid"``, and the
    import reduction copies node dicts wholesale rather than filtering within them.
    So an unrecognised key added to a node — a per-node ``preset_provenance`` block
    being the obvious candidate — does not get stripped on the way through; it
    reaches the create route and fails validation. The design describes a
    per-node block; this is why the export puts it at the top level instead.
    """

    def test_an_extra_key_inside_a_node_is_rejected_on_import(self):
        from pipelines.api.routes.create_pipeline import NodeConfigRequest

        node_dict = {
            "instanceId": "n_001",
            "nodeType": "mediaconvert-submit",
            "alias": "transcode",
            "category": "media_processing",
            "executionPattern": "lambda",
            "configuration": dict(_CONFIG),
            "presetProvenance": {"preset_id": "archive-4k-hevc", "origin": "system"},
        }

        with pytest.raises(ValidationError):
            NodeConfigRequest.model_validate(node_dict)

    def test_the_flat_provenance_fields_are_accepted_in_camel_case(self):
        # This is what actually carries provenance through: declared fields, not an
        # extra block. `populate_by_name` means either casing validates.
        from pipelines.api.routes.create_pipeline import NodeConfigRequest

        request = NodeConfigRequest.model_validate(
            {
                "instanceId": "n_001",
                "nodeType": "mediaconvert-submit",
                "alias": "transcode",
                "category": "media_processing",
                "executionPattern": "lambda",
                "configuration": {},
                "sourcePresetId": "archive-4k-hevc",
                "sourcePresetOrigin": "system",
                "sourcePresetVersion": "1.0.0",
            }
        )

        assert request.source_preset_id == "archive-4k-hevc"
        assert request.source_preset_origin == "system"

    def test_snake_case_also_validates(self):
        from pipelines.api.routes.create_pipeline import NodeConfigRequest

        request = NodeConfigRequest.model_validate(
            {
                "instance_id": "n_001",
                "node_type": "mediaconvert-submit",
                "alias": "transcode",
                "category": "media_processing",
                "execution_pattern": "lambda",
                "configuration": {},
                "source_preset_id": "archive-4k-hevc",
            }
        )

        assert request.source_preset_id == "archive-4k-hevc"

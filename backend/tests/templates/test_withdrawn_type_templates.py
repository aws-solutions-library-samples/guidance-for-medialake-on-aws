"""The types withdrawn from the system catalog still ship, and still hold.

Eleven schemas were removed from ``system_type_seeder.SYSTEM_CATALOG`` and
republished as importable templates. A removal like that can go wrong in two
opposite directions, and this file guards both:

1. **Silently still seeded.** Deleting the spec but leaving something behind —
   a namespace binding, a pipeline pinning the old id — means the withdrawal
   never really happened. So this asserts the withdrawn ids are absent from the
   seeder AND that nothing shipped still names them.
2. **Silently lost.** The seeder specs carried real design decisions in their
   field flags: the transcript namespace deliberately has no text field, its
   fields are all machine-written, its status enum is closed. Those decisions
   were covered by seeder tests that would simply have been deleted along with
   the specs. They moved here instead, asserted against the template bodies that
   now carry them.

"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from tests.shipped_templates import resource_dir

_REPO = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO / "extensions" / "templates" / "resources"
_PACKAGES = _REPO / "extensions" / "templates" / "packages"
_src = str(_REPO / "backend" / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


#: Every withdrawn type: its former system schema id and the template that
#: replaces it, with the sub-collection the template must be filed under.
WITHDRAWN: dict[str, tuple[str, str]] = {
    "sch-system-asset-transcript": ("transcript-summary-schema", "asset-schemas"),
    "sch-system-entity-organization": ("organization-entity-type", "entity-types"),
    "sch-system-entity-topic": ("topic-entity-type", "entity-types"),
    "sch-system-entity-story": ("story-entity-type", "entity-types"),
    "sch-system-segment-shot": ("shot-segment-schema", "segment-schemas"),
    "sch-system-segment-scene": ("scene-segment-schema", "segment-schemas"),
    "sch-system-segment-chapter": ("chapter-segment-schema", "segment-schemas"),
    "sch-system-segment-highlight": ("highlight-segment-schema", "segment-schemas"),
    "sch-system-segment-story": ("story-segment-schema", "segment-schemas"),
    "sch-system-segment-lyric-line": ("lyric-line-segment-schema", "segment-schemas"),
    "sch-system-observation-track-cue": ("track-cue-observation-schema", "segment-schemas"),
}

#: Content that never existed as a system schema — the relationship vocabulary and
#: the Interview type lived only in a deleted frontend fixture.
NEW_ONTOLOGY: dict[str, str] = {
    "interview-entity-type": "entity-types",
    "about-topic-relationship-type": "relationship-types",
    "affiliated-with-relationship-type": "relationship-types",
    "contains-interview-relationship-type": "relationship-types",
    "has-participant-relationship-type": "relationship-types",
    "mentions-relationship-type": "relationship-types",
}


def _manifest(entry_id: str, version: str = "1.0.0") -> dict:
    path = resource_dir(entry_id, version) / "manifest.yaml"
    assert path.is_file(), f"{entry_id}@{version} is not shipped ({path})"
    return yaml.safe_load(path.read_text())


def _body(entry_id: str, version: str = "1.0.0") -> dict:
    path = resource_dir(entry_id, version) / "body.json"
    assert path.is_file(), f"{entry_id}@{version} has no body ({path})"
    return json.loads(path.read_text())


def _fields(entry_id: str) -> dict[str, dict]:
    return {f["name"]: f for f in _body(entry_id)["fields"]}


class TestTheWithdrawalActuallyHappened:
    def test_the_seeder_side_is_pinned_in_the_schema_suite(self):
        """The two seeders cannot be imported here — the Schema Service uses
        Lambda-style bare ``domain.*`` imports that collide with this suite's
        aliasing, the same reason ``CreatePipelineRequest`` is absent from the
        shipped-content gate's ``_CONTRACTS``. Their half of this contract lives
        in ``tests/schema/workers/test_withdrawn_types_are_gone.py``, which reads
        the WITHDRAWN map below so the two files cannot list different types.
        """
        companion = (
            _REPO / "backend" / "tests" / "schema" / "workers" / "test_withdrawn_types_are_gone.py"
        )
        assert companion.is_file(), (
            "the seeder-side gate is missing — nothing now asserts the withdrawn "
            "ids are actually absent from SYSTEM_CATALOG"
        )
        assert "WITHDRAWN_SCHEMA_IDS" in companion.read_text()

    def test_no_shipped_template_body_pins_a_withdrawn_id(self):
        """The failure this prevents: `default-transcription-pipeline` named
        `sch-system-asset-transcript` as a literal. Once the schema is tenant-owned
        its id is minted per import, so a literal can only be a dangling pointer.
        """
        offenders: list[str] = []
        for body_path in sorted(_RESOURCES.glob("*/*/*/body.json")):
            entry_id = body_path.parent.parent.name
            version = body_path.parent.name
            text = body_path.read_text()
            for withdrawn_id in WITHDRAWN:
                if withdrawn_id in text:
                    offenders.append(f"{entry_id}@{version} -> {withdrawn_id}")
        assert not offenders, "shipped bodies still pin withdrawn system schema ids: " + ", ".join(
            offenders
        )

    def test_no_shipped_node_preset_pins_a_withdrawn_id(self):
        """Presets are seeded into every environment, so a dead id there is a
        pre-filled config that fails on first use."""
        offenders: list[str] = []
        for preset in sorted((_REPO / "extensions" / "nodes").glob("*/*/presets/*.json")):
            declared = json.loads(preset.read_text())
            serialized = json.dumps(declared.get("configuration", {}))
            for withdrawn_id in WITHDRAWN:
                if withdrawn_id in serialized:
                    offenders.append(f"{preset.relative_to(_REPO)} -> {withdrawn_id}")
        assert not offenders, (
            "shipped node presets still pin withdrawn system schema ids: " + ", ".join(offenders)
        )


class TestEveryWithdrawnTypeIsStillAvailable:
    @pytest.mark.parametrize(
        ("schema_id", "entry_id", "variant"),
        [(sid, eid, var) for sid, (eid, var) in sorted(WITHDRAWN.items())],
        ids=lambda v: str(v),
    )
    def test_it_ships_as_a_template_declaring_the_right_family(
        self, schema_id: str, entry_id: str, variant: str
    ) -> None:
        """V1 recorded a schema's scope and grain in `metadata.variant`, because the create
        URL was the only thing that carried them. V2 has one create route and the BODY says
        which family and plane — so the same claim is asserted against the body, and the
        variant is asserted ABSENT because it now selects nothing.

        The parametrised `variant` is kept as the expectation's source: it is what this type
        was, and the mapping below turns it into the (scope, plane) it becomes.
        """
        expected = {
            "entity-types": ("entity", "asset"),
            "relationship-types": ("relationship", "asset"),
            "segment-schemas": ("asset", "segment"),
            "asset-schemas": ("asset", "asset"),
        }[variant]
        manifest = _manifest(entry_id)
        body = _body(entry_id)
        assert manifest["metadata"]["kind"] == "schema"
        assert manifest["metadata"].get("variant") is None
        # An output contract keeps its own span, so it is asset-plane whatever it was filed as.
        if body.get("isOutputContract"):
            assert (body["scope"], body["plane"]) == ("asset", "asset")
        else:
            assert (body["scope"], body["plane"]) == expected

    @pytest.mark.parametrize(
        "entry_id",
        sorted([eid for eid, _ in WITHDRAWN.values()] + list(NEW_ONTOLOGY)),
    )
    def test_it_is_not_auto_deployed(self, entry_id: str) -> None:
        """The whole point of the move: available to import, absent unless asked
        for. `spec.hydration.auto` must be absent, and synth separately refuses a
        pinned entry whose manifest omits the marker — so the two directions of
        disagreement are both covered."""
        spec = _manifest(entry_id).get("spec", {})
        hydration = spec.get("hydration") or {}
        assert not hydration.get("auto", False), (
            f"{entry_id} declares hydration.auto — it would be instantiated at "
            "deploy, which is exactly what withdrawing it from the seeder avoided"
        )

    @pytest.mark.parametrize(
        "entry_id",
        sorted([eid for eid, _ in WITHDRAWN.values()] + list(NEW_ONTOLOGY)),
    )
    def test_it_is_not_pinned_in_the_deployment_hydration_lists(self, entry_id: str) -> None:
        constants = (_REPO / "infra" / "constants" / "_services" / "templates.py").read_text()
        # Only the pin tuples matter, not the prose around them.
        assert f'("{entry_id}"' not in constants, (
            f"{entry_id} is pinned for hydration in infra/constants"
        )


class TestTheTranscriptSummaryKeepsItsDesign:
    """These four assertions were seeder tests. The spec moved; the reasoning did
    not change, so they follow it rather than being deleted."""

    ENTRY = "transcript-summary-schema"

    def test_it_composes_nothing(self):
        """Composing `base` would claim the tenant-editable descriptive set twice and assert
        that "has a transcript" is a KIND of asset rather than a namespace an asset may or may
        not carry.

        In V2 there is no `composes` key to check: composition is a PROFILE mounting blocks, a
        separate record with its own routes. So what is asserted is that the body declares no
        composition of any spelling — a body that grew one would be declaring something the
        create route forbids.
        """
        body = _body(self.ENTRY)
        assert body.get("composes") is None
        assert "composes" not in body

    def test_it_never_carries_the_transcript_text(self):
        """An asset-whole production value is mirrored into the single META#CORE
        item, capped at 400 KB for the WHOLE asset core. One real transcript
        exceeds that and breaks every read of the asset, so the words stay on the
        segment plane and this namespace holds only the summary."""
        names = set(_fields(self.ENTRY))
        assert names == {
            "transcriptStatus",
            "transcriptLanguage",
            "transcriptModel",
            "transcriptLayer",
            "transcriptCueCount",
            "transcriptCharacterCount",
            "transcriptDurationSeconds",
            "transcriptClampedCount",
            "transcriptDroppedCount",
        }
        for forbidden in ("text", "transcript", "transcriptText", "segments"):
            assert forbidden not in names

    def test_every_field_reference_declares_only_addressing(self):
        """A run's report of what it did, and none of it human-editable.

        The CLAIM has not changed; where it is checked has. A V2 body's field entry is a
        reference — `fieldId`, `name`, optional `required` — and a field's type, capabilities
        and closed vocabulary are one fact each in the platform catalog, serving every block
        that mounts the field. So `systemDefined` and `editable` are not body concerns any
        more, and asserting their absence here is what keeps a reference from quietly growing
        per-declaration capability overrides that nothing would read.

        The catalog side (not editable, filterable, the enum actually closed) is asserted in
        `tests/schema/domain/test_transcript_summary_fields.py`, where the catalog imports.
        """
        for name, reference in _fields(self.ENTRY).items():
            assert set(reference) <= {"fieldId", "name", "required"}, (
                f"{name} carries {sorted(set(reference) - {'fieldId', 'name', 'required'})}; a "
                "reference addresses a catalog field, it does not redefine one."
            )
            assert reference.get("fieldId"), name


class TestTheSegmentTemplatesStayImportable:
    """Assertions about timeline LANES.

    Scoped to templates that are not output contracts. A contract schema is also
    `segment-schemas` now — contract-ness is a flag, not a grain — but it is not a lane:
    it has no `layer` to be addressed by, and it legitimately declares `timerange`
    because describing a timed span IS its contract. Judging it by lane rules would fail
    it for being what it is.
    """

    SEGMENTS = sorted(
        eid
        for eid, var in WITHDRAWN.values()
        if var == "segment-schemas" and not _body(eid).get("isOutputContract")
    )

    @pytest.mark.parametrize("entry_id", SEGMENTS)
    def test_it_is_on_the_segment_plane(self, entry_id: str) -> None:
        """What `variant: segment-schemas` used to say, said where V2 reads it."""
        assert _body(entry_id)["plane"] == "segment"

    @pytest.mark.parametrize("entry_id", SEGMENTS)
    def test_it_declares_its_lane(self, entry_id: str) -> None:
        """The lane IS the namespace now.

        V1 keyed a segment definition `SCHEMA#asset#segment#{layer}#{name}`, so `layer` was
        part of its address. In V2 the block's `namespace` is its identity and its lane —
        which is why these six migrated to their `layer` verbatim rather than being given a
        new name. A dotted namespace is required because the lane's display group is derived
        from the prefix: a bare `shots` would be the one lane whose group had to be invented.
        """
        namespace = _body(entry_id).get("namespace") or ""
        assert namespace, f"{entry_id} declares no namespace"
        assert "." in namespace, (
            f"{entry_id} declares the flat namespace {namespace!r}; a lane's display group is "
            "derived from the dotted prefix"
        )

    @pytest.mark.parametrize("entry_id", SEGMENTS)
    def test_it_does_not_declare_the_platform_injected_timerange(self, entry_id: str) -> None:
        """`timerange` is injected on every segment-grain schema, and an
        author-supplied field of that name is rejected outright (SCHEMA-007) —
        declaring it would make the template unimportable."""
        assert "timerange" not in _fields(entry_id)

    def test_the_lanes_are_the_ones_the_platform_stopped_shipping(self):
        lanes = {eid: _body(eid)["namespace"] for eid in self.SEGMENTS}
        assert lanes == {
            "chapter-segment-schema": "structure.chapters",
            "highlight-segment-schema": "editorial.highlights",
            "lyric-line-segment-schema": "audio.music.lyrics",
            "scene-segment-schema": "structure.scenes",
            "shot-segment-schema": "structure.shots",
            "story-segment-schema": "editorial.stories",
        }


class TestTheRelationshipVocabulary:
    RELATIONSHIPS = sorted(eid for eid, var in NEW_ONTOLOGY.items() if var == "relationship-types")

    @pytest.mark.parametrize("entry_id", RELATIONSHIPS)
    def test_it_carries_a_complete_relationship_contract(self, entry_id: str) -> None:
        """`validate_relationship_spec(require_complete=True)` runs at publish and
        needs source endpoints, target endpoints and a reverse label. Incomplete
        here means the schema imports and then cannot be published."""
        # Mirrors `schema.domain.relationship.CARDINALITIES`, which cannot be
        # imported here (see test_the_seeder_side_is_pinned_in_the_schema_suite).
        # The companion schema-suite file asserts this list matches the real one.
        cardinalities = {"one_to_one", "one_to_many", "many_to_one", "many_to_many"}

        relationship = _body(entry_id).get("relationship")
        assert relationship, f"{entry_id} has no relationship block"
        assert relationship["sourceTypes"], entry_id
        assert relationship["targetTypes"], entry_id
        assert relationship["reverseLabel"], entry_id
        assert relationship["cardinality"] in cardinalities, entry_id

    @pytest.mark.parametrize("entry_id", RELATIONSHIPS)
    def test_it_declares_no_presentation_block(self, entry_id: str) -> None:
        """Rejected on the relationship-types route (SCHEMA-026)."""
        assert "presentation" not in _body(entry_id)

    def test_every_endpoint_names_a_type_that_exists_or_the_reserved_asset(self):
        """An endpoint naming a type nothing ships is a link the dialogs can never
        offer. `asset` is reserved — it is how a relationship originates from the
        asset itself rather than from an entity."""

        def _type_name(entry_id: str) -> str:
            """The entity-type name an endpoint names — the namespace's last segment.

            V2 identity is the namespace, so `entity.review-subject` IS the type
            `reviewSubject`. Derived rather than stored so the body has one spelling of
            identity.
            """
            leaf = str(_body(entry_id)["namespace"]).rsplit(".", 1)[-1]
            head, *rest = leaf.split("-")
            return head + "".join(part.capitalize() for part in rest)

        available = {"asset"}
        for entry_id, variant in list(NEW_ONTOLOGY.items()):
            if variant == "entity-types":
                available.add(_type_name(entry_id))
        for entry_id, variant in WITHDRAWN.values():
            if variant == "entity-types":
                available.add(_type_name(entry_id))
        # The entity types the platform still seeds. Stated rather than
        # imported (see test_the_seeder_side_is_pinned_in_the_schema_suite); the
        # companion schema-suite file asserts this pair is still what is seeded.
        available |= {
            "person",
            "location",
            "narrative-location",
            "character",
            "production-location",
        }
        # Entity types shipped as templates outside this file's two maps (for
        # example `scene-entity-type`, a Has Participant source).
        for body_path in sorted(_RESOURCES.glob("schemas/*/*/body.json")):
            if json.loads(body_path.read_text()).get("scope") == "entity":
                available.add(_type_name(body_path.parent.parent.name))

        for entry_id in self.RELATIONSHIPS:
            relationship = _body(entry_id)["relationship"]
            endpoints = set(relationship["sourceTypes"]) | set(relationship["targetTypes"])
            unknown = sorted(endpoints - available)
            assert not unknown, f"{entry_id} names unavailable endpoint types {unknown}"


class TestTheTranscriptionSuitePairsThePipelineWithItsSchema:
    """Importing the pipeline alone would create a metadata step writing into a
    namespace that does not exist. The package is what prevents that."""

    def _package(self) -> dict:
        path = _PACKAGES / "transcription-suite" / "1.0.0" / "manifest.yaml"
        assert path.is_file()
        return yaml.safe_load(path.read_text())

    def test_it_declares_both_the_schema_and_the_pipeline(self):
        resources = {r["logical_id"]: r for r in self._package()["spec"]["resources"]}
        assert resources["schema.transcript.summary"]["resource_ref"] == (
            "transcript-summary-schema"
        )
        assert resources["pipeline.transcription.default"]["resource_ref"] == (
            "default-transcription-pipeline"
        )

    def test_the_schema_is_ordered_before_the_pipeline(self):
        """The pipeline writes the namespace the schema's block claims, so the schema
        has to exist first. Order in the resource list plus the declared dependency
        both say so."""
        order = [r["logical_id"] for r in self._package()["spec"]["resources"]]
        assert order.index("schema.transcript.summary") < order.index(
            "pipeline.transcription.default"
        )
        pipeline = next(
            r
            for r in self._package()["spec"]["resources"]
            if r["logical_id"] == "pipeline.transcription.default"
        )
        assert {"type": "references", "target": "schema.transcript.summary"} in (
            pipeline["dependencies"]
        )

    def test_the_pipeline_writes_the_namespace_the_schema_block_claims(self):
        """By name, never through ``{{ref:...}}``: a ref resolves to the block id, and no
        block claims a block id as a namespace, so the write would be refused."""
        from templates.domain.resource_refs import resource_ref_names

        body = _body("default-transcription-pipeline")
        assert "schema.transcript.summary" not in resource_ref_names(body)
        written = {
            (n.get("configuration") or {}).get("namespace")
            for n in body["nodes"]
            if n.get("nodeType") == "update-asset-metadata"
        } - {None}
        assert written == {_body("transcript-summary-schema")["namespace"]}

    def test_the_package_is_not_auto_hydrated(self):
        """It cannot be: the transcribe step needs a transcription provider
        onboarded in the Models Service with a stored Integration first, which a
        deploy has nobody present to supply."""
        spec = self._package()["spec"]
        assert not (spec.get("hydration") or {}).get("auto", False)
        constants = (_REPO / "infra" / "constants" / "_services" / "templates.py").read_text()
        assert '("transcription-suite"' not in constants

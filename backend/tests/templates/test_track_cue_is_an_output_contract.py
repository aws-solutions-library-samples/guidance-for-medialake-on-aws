"""`track-cue` is an output contract, not an observation.

The design retired the `observation` grain. `track-cue` was its only member, and it had already
been withdrawn from the auto-seeded catalog and republished as an importable template filed
under `segment-schemas` with `isOutputContract: true` — which is the V2 shape that expresses
what `grain=observation` was reaching for: **a producer contract that stores nothing and
mints no NAMESPACE record**.

What this closes is the residue, and the residue was doing real harm in three ways:

1. **The `observation` tag.** A tag is a search surface. A maintainer filtering the template
   catalog on `observation` would be looking for a class of schema the platform no longer
   has, and finding exactly one hit is worse than finding none — it reads as confirmation
   that the class still exists.
2. **"the grain below a segment"** in both the body description and the manifest. An output
   contract is not a *finer grain*; it stores nothing at all, which is a different kind of
   thing from a smaller unit. Describing it as a grain is precisely what made
   `grain=observation` look like a coordinate on the same axis as `whole` and `segment`,
   which is the modelling error that change corrected.
3. **No provenance field**, which the story's AC asks for by name. Without one, two
   producers' cues are indistinguishable inside one lane: a correction cannot be attributed
   and a bad run cannot be identified for removal. That is not a cosmetic gap in an *output
   contract* specifically — the whole point of the artifact is to describe what a producer
   emits.

The infra-side copy under `infra/custom_resources/seed_platform_templates/catalog/` is
**not** checked here: it is generated at synth from this canonical source and is gitignored,
so asserting against it would be asserting against a build artifact.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_RESOURCE = _REPO / "extensions/templates/resources/schemas/track-cue-observation-schema/1.0.0"


@pytest.fixture(scope="module")
def body() -> dict:
    return json.loads((_RESOURCE / "body.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def manifest() -> dict:
    return yaml.safe_load((_RESOURCE / "manifest.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def field_names(body) -> set[str]:
    """The names the body's field REFERENCES declare.

    A V2 body references catalog fields by minted id and carries no per-field type,
    capability or description — those are one fact per field in the platform catalog. So this
    file asserts *which* fields the contract declares, and the field-level claims live in
    `backend/tests/schema/domain/test_track_cue_provenance_fields.py`, where the catalog is
    importable (bare `domain.*` binds to `templates.domain` in this session).
    """
    return {f["name"] for f in body["fields"]}


class TestItIsTypedAsAnOutputContract:
    def test_the_output_contract_flag_is_set(self, body):
        """The flag is what makes it store nothing and mint no NAMESPACE record, whatever
        its grain — the replacement for sitting outside the governed `(scope, grain)`
        pairs."""
        assert body["isOutputContract"] is True

    def test_it_declares_its_family_and_plane_in_the_body(self, body, manifest):
        """`observation-schemas` was gone as a route already; now every variant is.

        V1 recorded a schema's scope and grain in the create URL alone. V2 has one create
        route and the body says which family and plane, so that is where this is asserted.

        **Asset plane, not segment** — and the reason is in this file's last class: it
        AUTHORS its own `timerange`. Injection is segment-plane only and declaring the
        injected field there is refused outright (SCHEMA-007), so an output contract that
        carries its own span cannot be a segment block.
        """
        assert manifest["metadata"].get("variant") is None
        assert body["scope"] == "asset"
        assert body["plane"] == "asset"
        assert body["namespace"] == "analysis.track-cue"

    def test_it_is_not_auto_seeded(self, manifest):
        """Seeding a type declares the platform guarantees it. This one had no producer and
        no consumer in the shipped pipelines, which is why it is importable instead."""
        assert "auto" not in (manifest["spec"].get("hydration") or {})


class TestTheRetiredGrainVocabularyIsGone:
    def test_observation_is_not_a_tag(self, manifest):
        """Tags are manifest metadata only now — a V2 block body has no `tags` slot, because a
        tag is how the CATALOG classifies a template, not part of the create contract."""
        assert "observation" not in manifest["metadata"]["tags"]

    def test_the_replacement_facts_are_tagged_instead(self, body, manifest):
        """Banning a tag is not the same as classifying the thing. `segment` is where it is
        addressable and `output-contract` is what it is."""
        assert {"segment", "output-contract"} <= set(manifest["metadata"]["tags"])

    @pytest.mark.parametrize("phrase", ["grain below a segment", "observation selector"])
    def test_no_description_calls_it_a_grain_or_a_selector(self, body, manifest, phrase):
        assert phrase not in body["description"]
        assert phrase not in manifest["metadata"]["description"]

    def test_the_descriptions_say_what_it_actually_is(self, body, manifest):
        assert "output contract" in body["description"].lower()
        assert "output contract" in manifest["metadata"]["description"].lower()

    def test_the_resource_id_still_carries_the_old_word_deliberately(self, manifest):
        """`track-cue-observation-schema` is NOT renamed. The id is the import handle: a
        tenant that already imported it, and the withdrawal contract in
        `test_withdrawn_type_templates.py` which maps
        `sch-system-observation-track-cue` → this id, both address it by that string.
        Renaming to tidy the vocabulary would break the mapping that records *why* the
        vocabulary changed. Asserted so nobody 'finishes the job'."""
        assert manifest["metadata"]["standalone_resource_id"] == "track-cue-observation-schema"


class TestItCarriesProvenance:
    """The AC's explicit requirement: re-typed as a segment-plane artifact **with a
    provenance field**."""

    @pytest.mark.parametrize("name", ["cueSource", "cueSourceVersion"])
    def test_the_provenance_fields_are_present(self, field_names, name):
        assert name in field_names, f"{name} missing; sorted = {sorted(field_names)}"

    def test_the_producer_and_its_version_are_two_fields(self, field_names):
        """A re-run of a NEWER version of the SAME producer is the common correction case.
        Collapsed into one string it is unfilterable — you cannot ask for "everything from
        this parser" or "everything before v2" without parsing the value, and parsing a
        provenance string is how it stops being trustworthy.

        That they are two, and that each is filterable, string-typed, not client-editable and
        carries prose saying why — all catalog facts now — is asserted in
        `tests/schema/domain/test_track_cue_provenance_fields.py`.
        """
        assert {"cueSource", "cueSourceVersion"} <= field_names


class TestTheAuthoredTimerangeSurvives:
    """`timerange` is authored here rather than injected, and that is not an oversight."""

    def test_timerange_is_authored_and_required(self, body):
        """Injection is segment-PLANE only, and declaring the injected field on that plane is
        refused (SCHEMA-007). An output contract carrying a time span has to declare its own —
        which is exactly why this contract is asset-plane.
        """
        reference = next(f for f in body["fields"] if f["name"] == "timerange")
        assert reference.get("required") is True

    def test_it_no_longer_ships_an_otio_prototype(self, body):
        """**The V1 prototype is gone, and its absence is the fix.**

        V1 required `constraints` on a `timerange` declaration, so this body shipped
        `{start_time: {value: 0, rate: 1}, duration: {...}}` purely to satisfy the gate — a
        shape declaration that read as data, and a reader who took it for defaults would think
        every cue starts at zero. `value` is INSTANCE data and
        cannot be demanded of a declaration, so the placeholder has nothing left to satisfy.
        """
        reference = next(f for f in body["fields"] if f["name"] == "timerange")
        assert "constraints" not in reference, (
            "the timerange reference carries constraints again. A field reference declares "
            "fieldId/name/required; the field's shape is one fact in the catalog."
        )


def test_the_body_and_manifest_agree_on_the_name():
    """Two files, one artifact. They are separately authored and separately consumed — the
    manifest by the catalog, the body by the create call — so agreement has to be asserted.
    """
    body = json.loads((_RESOURCE / "body.json").read_text(encoding="utf-8"))
    manifest = yaml.safe_load((_RESOURCE / "manifest.yaml").read_text(encoding="utf-8"))
    # The namespace IS the identity in V2 — there is no separate `name` — so agreement is
    # between the resource id and the namespace's last segment.
    assert body["namespace"] == "analysis.track-cue"
    leaf = body["namespace"].rsplit(".", 1)[-1]
    assert manifest["metadata"]["standalone_resource_id"].startswith(leaf)

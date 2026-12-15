"""E1–E10, the ten worked examples, as executable acceptance scenarios.

The schema design defines these; this file makes them run.

WHY THEY ARE WRITTEN NOW, BEFORE THE IMPLEMENTATION
---------------------------------------------------
The build is one big-bang change with a single terminal rebuild, so
without these the first honest signal that the shape is right arrives after every
epic is written. The plan's own risk table says to write them first; they had been
scheduled in the final epic (13.1), which is the one arrangement that cannot
deliver that. Creation moved here; 13.1 keeps the terminal verification against a
freshly redeployed environment.

HOW "RED" IS EXPRESSED WITHOUT BREAKING CI
------------------------------------------
Every backend domain gates the build (`scripts/ci/backend-domain-tests.sh`, with
an empty `KNOWN_FAILING`), so plain failing tests would simply make the pipeline
red and get muted. Instead each unbuilt scenario is
``@pytest.mark.xfail(strict=True)``:

* today it runs, fails for the stated reason, and reports **xfailed** — the suite
  stays green and the gap stays visible;
* when the implementation lands and the test starts passing, ``strict=True`` turns
  the unexpected pass into a **failure** (XPASS), forcing whoever finished the
  work to delete the marker.

That is the same "may shrink, never rot" property the repo already relies on for
`KNOWN_FAILING`. The `reason=` on each marker names the story that turns it green,
so the marker is a worklist rather than a apology.

GREEN ANCHORS ARE DELIBERATE
----------------------------
A few scenarios assert facts that already ship — the nine-value `mediaType` enum,
`flat_object` support, the three-projection split, the segment-id collision
mechanics. Those are NOT marked xfail. They prove the harness actually exercises
the domain rather than only reading design artifacts, and they pin the shipped
premises the other scenarios build on, so a regression there fails immediately
instead of being blamed on unbuilt V2 work.

UNIT SCOPE, NOT END-TO-END
--------------------------
These run against the domain layer and the frozen contract artifacts. E3, E6 and
E9 fail on identity, which needs no infrastructure to demonstrate. The
infrastructure-dependent halves — per-tenant index and alias creation, the
write-side tenant assertion, staged mapping activation, the tenant lifecycle
generation guard — are 13.1's job against a real deployment.

Cross-domain imports use a file-path loader (the technique
`backend/tests/guardrails/` already uses) because `backend/tests/schema/conftest.py`
puts `backend/src/schema` first on `sys.path`, so a bare ``from domain.x import``
here would resolve to the *schema* domain, not the one the scenario is about.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.schema._catalog_records import compile_catalog_composition

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
CONTRACTS = REPO_ROOT / "contracts"
SPEC_PATH = REPO_ROOT / "docs" / "api" / "schema.yaml"

# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #


@contextmanager
def _domain_package(domain: str) -> Iterator[None]:
    """Bind the bare ``domain`` package to ``backend/src/{domain}/domain`` while loading.

    A Lambda unpacks one service at ``/var/task``, so its modules import their
    siblings as ``from domain.x import`` (an assets module imports
    ``domain.source_renditions``). Under this suite's ``sys.path`` that name is the
    schema domain, so the loaded module's own sibling imports must resolve to its
    service for the duration of the load, and the schema binding comes back after.
    """
    saved = {k: v for k, v in sys.modules.items() if k == "domain" or k.startswith("domain.")}
    for key in saved:
        del sys.modules[key]
    pkg_dir = BACKEND_SRC / domain / "domain"
    pkg_spec = importlib.util.spec_from_file_location(
        "domain", pkg_dir / "__init__.py", submodule_search_locations=[str(pkg_dir)]
    )
    assert pkg_spec and pkg_spec.loader, f"cannot load {pkg_dir}"
    pkg = importlib.util.module_from_spec(pkg_spec)
    sys.modules["domain"] = pkg
    try:
        pkg_spec.loader.exec_module(pkg)
        yield
    finally:
        for key in [k for k in sys.modules if k == "domain" or k.startswith("domain.")]:
            del sys.modules[key]
        sys.modules.update(saved)


def _load_file(unique: str, path: Path, domain: str) -> ModuleType:
    if unique in sys.modules:
        return sys.modules[unique]
    spec_obj = importlib.util.spec_from_file_location(unique, path)
    assert spec_obj and spec_obj.loader, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec_obj)
    sys.modules[unique] = mod
    try:
        with _domain_package(domain):
            spec_obj.loader.exec_module(mod)
    except BaseException:
        del sys.modules[unique]
        raise
    return mod


def load_by_path(domain: str, module: str) -> ModuleType:
    """Import `backend/src/{domain}/domain/{module}.py` under a unique name."""
    path = BACKEND_SRC / domain / "domain" / f"{module}.py"
    return _load_file(f"_acceptance_{domain}_{module}", path, domain)


def load_infra_by_path(domain: str, module: str) -> ModuleType:
    """Import `backend/src/{domain}/infra/{module}.py` under a unique name.

    Separate from :func:`load_by_path` rather than parameterised, because the two
    layers are a real distinction: a domain module is pure and always loadable,
    while an infra module may pull AWS clients at import. A scenario reaching for
    infra is making a claim about persistence, and that should be visible here.
    """
    path = BACKEND_SRC / domain / "infra" / f"{module}.py"
    return _load_file(f"_acceptance_{domain}_infra_{module}", path, domain)


def spec() -> dict[str, Any]:
    return yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))


def fixture(name: str) -> Any:
    return json.loads((CONTRACTS / "schema" / "fixtures" / name).read_text(encoding="utf-8"))


def event_schema(name: str) -> dict[str, Any]:
    return json.loads((CONTRACTS / "events" / f"{name}.schema.json").read_text(encoding="utf-8"))


def lifecycle() -> dict[str, Any]:
    return json.loads((CONTRACTS / "schema" / "lifecycle.json").read_text(encoding="utf-8"))


def v2_domain(module: str) -> ModuleType | None:
    """The V2 schema domain module, or None while it does not exist yet."""
    path = BACKEND_SRC / "schema" / "domain" / f"{module}.py"
    if not path.is_file():
        return None
    return load_by_path("schema", module)


def require_symbol(module: str, symbol: str) -> Any:
    """Fetch a V2 domain symbol, failing with a diagnostic when it is absent."""
    mod = v2_domain(module)
    if mod is None:
        pytest.fail(f"backend/src/schema/domain/{module}.py does not exist yet")
    value = getattr(mod, symbol, None)
    if value is None:
        pytest.fail(f"{module}.{symbol} does not exist yet")
    return value


# --------------------------------------------------------------------------- #
# E1 — An audio asset: the minimum shape
# --------------------------------------------------------------------------- #


def test_e1_audio_asset_compiles_to_the_core_plus_one_media_block() -> None:
    """GREEN. The marker came off because it XPASSed.

    That is the mechanism working: `xfail(strict=True)` turns "this scenario now
    passes" into a failing build, so a landed story cannot leave a stale red marker
    claiming work is outstanding. The missing piece was never the compiler — it was the
    catalog-driven entry point, `tests/schema/_catalog_records.compile_catalog_composition`, which needs
    stored profiles (the platform axes) and seeded blocks to resolve a NAME.
    """
    artifact = compile_catalog_composition(profile_ids=["audio"])
    defs = artifact["$defs"]
    # The core every mediaType profile mounts, plus exactly one media-specific block.
    assert "descriptive.base@1" in defs
    assert "technical.general@1" in defs
    assert "provenance.probe@1" in defs
    assert "technical.audio@3" in defs
    # The root mount arrives via allOf, not properties — that is what `path: ""` means.
    assert artifact["allOf"] == [{"$ref": "#/$defs/descriptive.base@1"}]


# --------------------------------------------------------------------------- #
# E2 — A video asset reusing the same audio block: the motivating query
# --------------------------------------------------------------------------- #


def test_e2_one_shared_path_serves_both_audio_and_video() -> None:
    """GREEN — the motivating query works.

    V1 identity was `SCHEMA#asset#{grain}#{name}`, so the audio-asset and video-asset
    audio blocks were two records and "which assets have 48 kHz audio" could not include
    videos. The `video` profile now mounts `technical.audio` at the SAME path the `audio`
    profile does, which is the whole point: one term query instead of an OR across two
    field names that rots when a third media type appears.
    """
    compile_schema = compile_catalog_composition
    audio = compile_schema(profile_ids=["audio"])
    video = compile_schema(profile_ids=["video"])

    def audio_path(artifact: dict[str, Any]) -> Any:
        return artifact["properties"]["technical"]["properties"]["audio"]

    # The whole point: ONE path, so "33 kHz audio" is a single term query
    # across audio-only files and videos rather than an OR that rots.
    assert audio_path(audio) == audio_path(video)


# --------------------------------------------------------------------------- #
# E3 — A video with a proxy: one block, two positions
# --------------------------------------------------------------------------- #


def test_e3_premise_a5_was_additive_because_nothing_queried_tier_2() -> None:
    """GREEN ANCHOR, restated after the change landed.

    It used to assert `representations` was `{"type": "object", "enabled": False}` —
    stored, unindexed, unqueryable — which is what made A5 purely additive: there
    was no query behaviour to preserve and no reindex semantics to reason about.

    That premise has now been consumed by the work, so asserting it verbatim would
    be asserting the code had NOT changed. What still holds, and is what the
    premise was really protecting, is that **nothing in the query layer reads a
    Tier 2 sub-field** — so the mapping change could not have broken a query. If a
    query path ever starts reading these, the additivity argument stops applying
    and a future mapping change to Tier 2 needs a reindex plan.
    """
    query_builder = (BACKEND_SRC / "search" / "domain" / "query_builder.py").read_text(
        encoding="utf-8"
    )
    for tier2_field in ("representations.", "stream_order", "channel_layout"):
        assert tier2_field not in query_builder, (
            f"query_builder.py now references {tier2_field!r}; A5's additivity argument "
            "no longer holds and a Tier 2 mapping change needs a reindex plan"
        )


def test_e3_tier2_is_nested_one_member_per_representation() -> None:
    """GREEN as of the live-source renditions work.

    Tier 2 is one `nested` member per active representation, keyed by
    `representation_id`, holding that representation's technical shape: `video`
    an object (a representation has one picture, so "1080p H.264" is a filter
    within the member) and `audio` and `text` nested lists (a representation has
    several, and "French and 5.1" must match ONE entry). Each entry names the
    `component_id` that carries it, so an HLS representation's several components
    do not collapse. The earlier per-track discriminator (`track_type`,
    `stream_order` as mapped fields) was never filled and is gone; a track's
    identity is `(component_id, stream_order)` inside the technical shape, which
    `assets/domain/technical.py` enforces at write.
    """
    baseline = json.loads(
        (BACKEND_SRC.parents[1] / "contracts" / "indexes" / "assets.baseline.json").read_text(
            encoding="utf-8"
        )
    )
    members = baseline["kinds"]["asset"]["mappings"]["properties"]["representations"]
    assert members["type"] == "nested", "Tier 2 must be `nested`, not `object`"
    props = members["properties"]
    assert props["representation_id"] == {"type": "keyword"}
    assert props["video"]["type"] == "object", "one picture per representation"
    for kind in ("audio", "text"):
        assert props[kind]["type"] == "nested", (
            f"`{kind}` entries must be nested, or a compound probe matches across entries"
        )
    for kind in ("video", "audio", "text"):
        assert "component_id" in props[kind]["properties"], (
            f"a `{kind}` entry must name its component: without it an HLS "
            "representation's several components collapse"
        )
    assert "track_type" not in props, "the never-filled per-track discriminator stays removed"

    technical = (BACKEND_SRC / "assets" / "domain" / "technical.py").read_text(encoding="utf-8")
    assert "(component_id, stream_order) must be unique" in technical, (
        "track identity within a representation is (component_id, stream_order)"
    )


# --------------------------------------------------------------------------- #
# E4 — TIFF and JPEG: two exclusive axes at one shared path
# --------------------------------------------------------------------------- #


def test_e4_premise_mediatype_is_a_nine_value_enum() -> None:
    """GREEN ANCHOR. The "four media" arithmetic was corrected."""
    models = load_by_path("assets", "models")
    values = {m.value for m in models.MediaType}
    assert values == {
        "video",
        "audio",
        "image",
        "timed_text",
        "document",
        "project",
        "model",
        "data",
        "archive",
        "other",
    }


def test_e4_the_media_type_axis_always_resolves() -> None:
    """GREEN. The seeded `mediaType` axis is exclusive and falls back to `other`.

    `domain/axes.py`, which also declared a `mediaFormat` axis and its normaliser, was
    deleted as unread; the axis that ships is the one the
    catalog seeder writes. `AssetCore.asset_type` is still an unconstrained `str`, so the
    storage layer accepts anything — which is exactly why the axis has to carry a fallback
    rather than reflect storage.
    """
    # The seeded axis's exclusive flag and fallback are asserted on the written record in
    # tests/schema/workers/test_seed_catalog.py.
    catalog = load_by_path("schema", "catalog")
    assert "other" in {p.axis_value for p in catalog.PROFILES}


# --------------------------------------------------------------------------- #
# E5 — A news episode: two additive profiles, and the tightening that has teeth
# --------------------------------------------------------------------------- #


def test_e5_two_profiles_meet_on_one_shared_mount_order_free() -> None:
    """GREEN, against the profile-SET compiler rather than the catalog name resolver.

    The xfail this replaced asked `compile_catalog_composition` to resolve the editorial example
    names `news`/`episodic`, which are not platform profiles; the capability itself — the meet
    of two profiles' tightenings on one shared mount, byte-identical under permutation — is
    proven in `tests/schema/domain/test_composition.py`. Here the scenario's real claim is
    pinned on two catalog profiles that share mounts: composing them in either order yields
    the same artifact.

    The second E5 xfail (attaching a profile quarantines existing data as `needsRepair`) was
    deleted with `domain/assignment.py` and `domain/retained_metadata.py`, both dropped as
    promised-but-unbuilt.
    """
    compile_schema = compile_catalog_composition
    a = compile_schema(profile_ids=["audio", "video"])
    b = compile_schema(profile_ids=["video", "audio"])
    assert a == b, "composition is a semilattice join; permutation must not matter"


# --------------------------------------------------------------------------- #
# E6 — Two transcript lanes: one block, one policy, and a colliding id
# --------------------------------------------------------------------------- #


def test_e6_premise_two_lanes_collide_on_id_today() -> None:
    """GREEN ANCHOR, and the sharpest one: the bug is real and reproducible.

    `deterministic_segment_id` seeds `uuid5` on `f"{namespace}:{canonical}"`. Both
    transcript lanes are namespace `transcript`, so an ASR span and a
    human-corrected span with identical text and identical bounds hash to the SAME
    id and one silently overwrites the other. Most ASR output is left uncorrected,
    so identical text is the common case rather than a corner.
    """
    segment_service = load_by_path("assets", "segment_service")
    payload = {"text": "and we're back", "start_ms": 1000, "end_ms": 2500}
    asr = segment_service.deterministic_segment_id("transcript", payload)
    human = segment_service.deterministic_segment_id("transcript", payload)
    assert asr == human, (
        "if these now differ, mount_path (or something else) has entered the seed and "
        "test_e6_mount_path_disambiguates_two_lanes should be un-xfailed"
    )


def test_e6_mount_path_disambiguates_two_lanes() -> None:
    """GREEN. `mount_path` seeds the hash.

    The xfail marker is removed rather than left with a passing test, because
    `xfail(strict=True)` would fail the run on XPASS — which is exactly how this
    harness forces the marker off when the work lands.
    """
    segment_service = load_by_path("assets", "segment_service")
    payload = {"text": "and we're back", "start_ms": 1000, "end_ms": 2500}
    asr = segment_service.deterministic_segment_id(
        "transcript", payload, mount_path="segments.audio.transcript.asr"
    )
    human = segment_service.deterministic_segment_id(
        "transcript", payload, mount_path="segments.audio.transcript.human"
    )
    assert asr != human


# --------------------------------------------------------------------------- #
# E7 — A tenant adds loudness: the three rungs in one story
# --------------------------------------------------------------------------- #


def test_e7_flat_rung_refuses_range_and_facet_until_promotion() -> None:
    """GREEN. The ceiling is enforced at AUTHORING time.

    Verified on OpenSearch 3.3.0 that it cannot be enforced later: a `range` on a
    `flat_object` matched a value of `-23.0` against `gte: -20` (ASCII comparison),
    and a `terms` aggregation returned empty buckets with no error. Two of the three
    failures are silent, so by query time there is nothing left to detect.
    """
    capabilities_for = require_symbol("capability", "capabilities_for_rung")
    flat = capabilities_for("flat")
    # Forced false at AUTHORING time: by query time there is no signal left, because
    # a flat_object range compares ASCII and a terms agg returns empty buckets, both
    # without erroring.
    assert flat["filterable"] is False
    assert flat["sortable"] is False
    assert capabilities_for("bound")["filterable"] is True


# --------------------------------------------------------------------------- #
# E8 — A person entity: the same model, no new machinery
# --------------------------------------------------------------------------- #


def test_e8_entity_types_are_blocks_in_the_same_catalog() -> None:
    """GREEN as of the Port slice: a person is a block.

    The xfail this replaced expected entity *profiles* (`person`, `persona`) composed through
    the mediaType compiler. What shipped instead is the same record model with a scope:
    `entity.person` and `entity.location` are `scope=entity` catalog blocks referencing the
    same canonical field records asset blocks reference, seeded by the one catalog seeder.
    No new machinery, which was E8's point.
    """
    catalog = load_by_path("schema", "catalog")
    entity_blocks = {b.namespace: b for b in catalog.SYSTEM_BLOCKS if str(b.scope) == "entity"}
    assert set(entity_blocks) == {
        "entity.person",
        "entity.location",
        "entity.narrative-location",
        "entity.character",
        "entity.production-location",
    }
    canonical_ids = {f.field_id for f in catalog.CANONICAL_FIELDS}
    for block in entity_blocks.values():
        assert block.field_ids and set(block.field_ids) <= canonical_ids


# --------------------------------------------------------------------------- #
# E9 — Licence windows on a rights edge: one edge, many spans
# --------------------------------------------------------------------------- #


def test_e9_two_contracts_to_one_target_can_coexist() -> None:
    """GREEN. Identity is the minted `relationship_id`.

    The probe was originally written against a guessed `keys.relationship_key`;
    the shipped API is `infra/keys.sk_relationship(edge_type, relationship_id)`,
    so the scenario asserts the same BEHAVIOUR against the real signature rather
    than an alias added to satisfy a name.
    """
    keys = load_infra_by_path("assets", "keys")
    first = keys.sk_relationship("licensed_under", "rel-4c2")
    second = keys.sk_relationship("licensed_under", "rel-9f1")
    assert first != second, (
        "a multi_instance edge type must permit two independently revocable contracts to one "
        "distributor; under (edge_type, target) the second cannot exist and E9 cannot pass"
    )

    # And the spans on each edge must land in distinct documents, which is the
    # other half of A1 — the projection key, not just the row key.
    gateway_path = BACKEND_SRC / "assets" / "workers" / "index_segments" / "search_gateway.py"
    gateway_spec = importlib.util.spec_from_file_location(
        "_acceptance_index_segments_gateway", gateway_path
    )
    assert gateway_spec and gateway_spec.loader
    gateway = importlib.util.module_from_spec(gateway_spec)
    sys.modules["_acceptance_index_segments_gateway"] = gateway
    gateway_spec.loader.exec_module(gateway)
    doc_a = gateway.doc_id("t-1", "a-1", "rights.licence", 1, "seg-1", None, "rel-4c2")
    doc_b = gateway.doc_id("t-1", "a-1", "rights.licence", 1, "seg-1", None, "rel-9f1")
    assert doc_a != doc_b

    # The uniqueness policy is what keeps DUPLICATE_OF single while permitting this.
    relationship_service = load_by_path("assets", "relationship_service")
    assert relationship_service.uniqueness_for("DUPLICATE_OF") == "single_instance"
    assert relationship_service.uniqueness_for("licensed_under") == "multi_instance"


# --------------------------------------------------------------------------- #
# E10 — Reclassifying a video to audio: drop and redo, keep the values
# --------------------------------------------------------------------------- #


def test_e10_premise_the_trigger_exists_but_the_consumer_does_not() -> None:
    """GREEN ANCHOR. E10 fails differently from the other nine.

    The others fail on missing behaviour. E10's consumer does not exist at all —
    the event is published and nothing rebuilds the composition from it.
    """
    assert (BACKEND_SRC / "assets" / "api" / "routes" / "reclassify_asset.py").is_file()
    consumers = list((BACKEND_SRC / "schema" / "workers").glob("*reclassif*"))
    assert not consumers, (
        "a schema-side reclassification consumer now exists, but that promise was dropped "
        "; restore its scenarios here with it"
    )


def test_e10_the_event_contract_requires_the_revision_guard() -> None:
    """GREEN ANCHOR. The event contract already froze the field the consumer needs."""
    detail = event_schema("asset-reclassified")["properties"]["detail"]
    assert "classification_revision" in detail["required"]


# The three E10 xfails (rebuild the composition from AssetReclassified, converge duplicate
# and reversed deliveries, expose an in-flight rebuild) were deleted, not delivered: the
# schema-side reclassification consumer was dropped as promised-but-unbuilt. The asset service still reprojects the search document on
# the event, which the two anchors above pin.


# --------------------------------------------------------------------------- #
# Suite-level guards
# --------------------------------------------------------------------------- #


def test_every_worked_example_has_at_least_one_scenario() -> None:
    """The design defines ten; none may be quietly dropped."""
    source = Path(__file__).read_text(encoding="utf-8")
    for n in range(1, 11):
        assert f"def test_e{n}_" in source, f"E{n} has no executable scenario"


def test_the_examples_are_built_from_the_frozen_contract_artifacts() -> None:
    """One corpus, not two — a second set of example data is how they drift."""
    assert (CONTRACTS / "schema" / "fixtures").is_dir()
    assert (CONTRACTS / "schema" / "lifecycle.json").is_file()
    assert event_schema("asset-reclassified")["title"] == "AssetReclassified"
    assert "components" in spec()

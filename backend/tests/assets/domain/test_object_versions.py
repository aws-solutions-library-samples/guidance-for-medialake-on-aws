"""S3 object versions in the Asset Service.

Each test states the behaviour the plan requires and cites its finding or decision id.

Covered here:

* V2 — a version row keeps the object version id, and delivery presigns it.
* R2 — a claimed version (``version_of``) leaves one current location.
* The known-uri registration table (``TOUCHED``, ``restorable``).
* A late older object version is ``LATE_VERSION``, not a no-op.

Restore copies bytes back through the connector Worker; its catalog side is
covered by ``test_versions.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from domain import media_delivery
from domain.registration import Decision, registration_decision
from domain.versions import supersede_representation

URI = "s3://versioned-bucket/shows/ep01.mp4"


CUR = "01CURRENT0000000000000000A"


def _meta(content_hash: str) -> dict:
    return {
        "PK": "TENANT#t1#ASSET#a1",
        "SK": "REP#rep-1#META",
        "representation_id": "rep-1",
        "asset_id": "a1",
        "current_version_id": CUR,
        "content_hash": content_hash,
        "purposes": ["source_original"],
        "structure": "single_file",
        "status": "active",
    }


def _subtree(object_version_id: str, content_hash: str, size: int = 100) -> list[dict]:
    return [
        {
            "entity_type": "component",
            "component_id": "comp-1",
            "role": "primary",
            "content_hash": content_hash,
            "size_bytes": size,
        },
        {
            "entity_type": "location",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "root_id": "r-versioned-bucket",
            "key": "shows/ep01.mp4",
            "provider": "s3",
            "uri": URI,
            "content_hash": content_hash,
            "object_version_id": object_version_id,
            "storage_status": "available",
        },
    ]


# ---------------------------------------------------------------------------
# V2 — prior versions stay fetchable
# ---------------------------------------------------------------------------


def test_superseded_version_row_keeps_the_object_version_id():
    repo = MagicMock()
    repo.get_representation.return_value = _meta("h-1")
    repo.get_representation_version.return_value = {"version_id": CUR, "order_key": "1#"}
    repo.get_representation_subtree.return_value = _subtree("v-1", "h-1")

    supersede_representation(
        repo,
        tenant_id="t1",
        asset_id="a1",
        rep_id="rep-1",
        new_content_hash="h-2",
        origin="connector_run",
        user_id="u1",
    )

    prior = repo.supersede_representation.call_args.kwargs["prior_row"]
    (location,) = prior["component_locations"]
    assert location["object_version_id"] == "v-1"
    assert location["root_id"] == "r-versioned-bucket" and location["key"] == "shows/ep01.mp4"
    assert "s3_version_id" not in location


def test_presigned_delivery_targets_the_location_object_version():
    presigner = MagicMock(return_value="https://signed")
    location = {"uri": URI, "object_version_id": "v-1", "origin": "connector"}

    media_delivery.delivery_for(
        location, purpose="source_original", presigner=presigner, media_domain=""
    )

    args, kwargs = presigner.call_args
    assert args == ("versioned-bucket", "shows/ep01.mp4")
    assert kwargs == {"version_id": "v-1"}


def test_presigned_delivery_without_a_version_is_unchanged():
    """Pinned so unversioned delivery stays as it is."""
    presigner = MagicMock(return_value="https://signed")

    url, delivery = media_delivery.delivery_for(
        {"uri": URI, "origin": "connector"},
        purpose="source_original",
        presigner=presigner,
        media_domain="",
    )

    assert (url, delivery) == ("https://signed", media_delivery.DELIVERY_PRESIGNED)
    assert presigner.call_args.args[:2] == ("versioned-bucket", "shows/ep01.mp4")
    assert presigner.call_args.kwargs == {}


# ---------------------------------------------------------------------------
# The known-uri registration table
# ---------------------------------------------------------------------------


def _hit(content_hash: str | None, object_version_id: str | None) -> dict:
    return {
        "PK": "TENANT#t1#ASSET#a1",
        "representation_id": "rep-1",
        "component_id": "comp-1",
        "location_id": "loc-1",
        "content_hash": content_hash,
        "object_version_id": object_version_id,
    }


def _decide(hit: dict, *, incoming_hash, incoming_version, versioned=True):
    return registration_decision(
        location_hit=hit,
        hash_hits=[],
        object_tags={},
        incoming_hash=incoming_hash,
        incoming_object_version_id=incoming_version,
        bucket_versioned=versioned,
    )


def test_versioned_same_bytes_new_object_version_is_touched():
    result = _decide(_hit("h-1", "v-1"), incoming_hash="h-1", incoming_version="v-2")
    assert result.decision.value == "touched"


def test_versioned_same_object_version_is_a_no_op():
    result = _decide(_hit("h-1", "v-1"), incoming_hash="h-1", incoming_version="v-1")
    assert result.decision is Decision.NO_OP


def test_versioned_new_bytes_is_a_restorable_new_version():
    result = _decide(_hit("h-1", "v-1"), incoming_hash="h-2", incoming_version="v-2")
    assert result.decision is Decision.NEW_VERSION
    assert result.context.get("prior_restorable") is True


def test_versioned_hashless_new_object_version_is_held_for_a_hash():
    result = _decide(_hit("h-1", "v-1"), incoming_hash=None, incoming_version="v-2")
    assert result.decision is Decision.HASH_PENDING
    assert result.context["prior_object_version_id"] == "v-1"


def test_versioned_hashless_new_object_version_with_a_new_size_is_a_new_version():
    result = registration_decision(
        location_hit=_hit("h-1", "v-1"),
        hash_hits=[],
        object_tags={},
        incoming_hash=None,
        incoming_size=20,
        prior_size=10,
        incoming_object_version_id="v-2",
    )
    assert result.decision is Decision.NEW_VERSION
    assert result.context["prior_restorable"] is True


def test_unversioned_same_bytes_is_touched():
    result = _decide(_hit("h-1", None), incoming_hash="h-1", incoming_version=None, versioned=False)
    assert result.decision.value == "touched"


def test_unversioned_new_bytes_is_a_non_restorable_new_version():
    result = _decide(_hit("h-1", None), incoming_hash="h-2", incoming_version=None, versioned=False)
    assert result.decision is Decision.NEW_VERSION
    assert result.context.get("prior_restorable") is False


def test_new_bytes_on_a_known_uri_is_a_new_version_today():
    """Already true with today's signature; pinned so the rework keeps it."""
    result = registration_decision(
        location_hit=_hit("h-1", None), hash_hits=[], object_tags={}, incoming_hash="h-2"
    )
    assert result.decision is Decision.NEW_VERSION


# ---------------------------------------------------------------------------
# Late and repeated object versions
# ---------------------------------------------------------------------------


def _late(hit, *, incoming_version, incoming_sequencer, **extra):
    return registration_decision(
        location_hit=hit,
        hash_hits=[],
        object_tags={},
        incoming_hash=extra.pop("incoming_hash", "h-0"),
        incoming_object_version_id=incoming_version,
        incoming_sequencer=incoming_sequencer,
        bucket_versioned=True,
        **extra,
    )


def test_an_older_event_for_an_unseen_object_version_is_a_late_version():
    hit = {**_hit("h-2", "v-2"), "last_sequencer": "00B"}
    result = _late(hit, incoming_version="v-0", incoming_sequencer="00A")
    assert result.decision is Decision.LATE_VERSION
    assert result.context["location"] is hit


def test_a_late_event_is_not_a_no_op_or_a_new_version():
    hit = {**_hit("h-2", "v-2"), "last_sequencer": "0B"}
    # Sequencers compare as padded hex, so "9" is older than "0B" and "0C" is not.
    assert _late(hit, incoming_version="v-1", incoming_sequencer="9").decision is (
        Decision.LATE_VERSION
    )
    assert _late(hit, incoming_version="v-3", incoming_sequencer="0C").decision is (
        Decision.NEW_VERSION
    )


def test_an_object_version_the_location_knows_is_a_no_op_even_when_older():
    hit = {
        **_hit("h-2", "v-2"),
        "last_sequencer": "00B",
        "known_object_version_ids": ["v-0", "v-2"],
    }
    result = _late(hit, incoming_version="v-0", incoming_sequencer="00A")
    assert result.decision is Decision.NO_OP


def test_a_known_version_without_a_hash_on_the_location_asks_to_attach_one():
    result = _late(
        _hit(None, "v-1"),
        incoming_version="v-1",
        incoming_sequencer=None,
        incoming_hash="h-1",
    )
    assert result.decision is Decision.NO_OP
    assert result.context["attach_hash"] is True


# ---------------------------------------------------------------------------
# Explicit version_of link
# ---------------------------------------------------------------------------


def test_version_of_names_the_target_when_the_uri_is_new():
    result = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={},
        version_of={"asset_id": "a9", "representation_id": "rep-9"},
    )
    assert result.decision is Decision.VERSION_OF
    assert result.context["asset_id"] == "a9"
    assert result.context["representation_id"] == "rep-9"


def test_the_version_of_tag_is_no_longer_read():
    result = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-version-of": "a9/rep-9"},
    )
    assert result.decision is Decision.NEW_ASSET


# ---------------------------------------------------------------------------
# R2 — a claimed version leaves exactly one current location
# ---------------------------------------------------------------------------


def _resolved_location(uri: str):
    from domain.register_request import StorageLocationIn

    from tests.assets.location_helpers import resolve_synthetic, wire_loc

    loc = StorageLocationIn.model_validate(wire_loc(uri, storageClass="STANDARD"))
    resolve_synthetic(loc, "t1")
    return loc


def test_claimed_version_retires_the_previous_location():
    from api.routes import create_asset as mod

    req = SimpleNamespace(
        source="connector",
        size=10,
        connector_id="conn-1",
        produced_by=None,
        suppress_triggers=False,
        checksum=SimpleNamespace(algorithm="CRC64NVME", value="h-new"),
        storage_location=_resolved_location("s3://b/new.mp4"),
    )
    ctx = SimpleNamespace(user_id="u1", tenant_id="t1", correlation_id="c1")
    old_location = {
        "entity_type": "location",
        "component_id": "comp-1",
        "location_id": "loc-old",
        "uri": "s3://b/old.mp4",
        "storage_status": "available",
    }
    with (
        patch.object(mod, "_repository") as repo,
        patch.object(mod, "supersede_representation") as supersede,
        patch.object(mod, "publish_event"),
    ):
        repo.find_meta_core.return_value = {"asset_id": "a1"}
        repo.get_representation_subtree.return_value = [
            {"entity_type": "component", "component_id": "comp-1"},
            old_location,
        ]
        supersede.return_value = {
            "asset_id": "a1",
            "representation_id": "rep-1",
            "from_version_id": "ver-1",
            "to_version_id": "ver-2",
            "purposes": ["source_original"],
            "structure": "single_file",
            "size_bytes": 10,
        }
        mod._apply_claimed_version(
            ctx, req, {"asset_id": "a1", "representation_id": "rep-1"}, "h-new"
        )

    # The previous location must stop being a current candidate (deleted, or moved to
    # history); otherwise resolve picks whichever location id sorts first.
    touched_old = [c for c in repo.mock_calls if "loc-old" in repr(c)]
    assert touched_old, repo.mock_calls


def test_the_version_listing_names_each_versions_object_version():
    from domain.versions import version_listing

    out = version_listing(
        {
            "current_version_id": "ver-2",
            "last_seen_at": "2026-11-16T00:00:00Z",
            "last_seen_object_version_id": "v-4",
        },
        [
            {
                "version_id": "ver-1",
                "order_key": "1#",
                "component_locations": [{"uri": URI, "object_version_id": "v-1"}],
            },
            {
                "version_id": "ver-2",
                "order_key": "2#",
                "restorable": False,
                "component_locations": [{"uri": URI}],
            },
        ],
        _subtree("v-4", "h-3"),
    )
    assert out["current_version_id"] == "ver-2"
    assert out["current_detail"]["object_version_id"] == "v-4"
    assert out["current_detail"]["last_seen_at"] == "2026-11-16T00:00:00Z"
    assert out["current_detail"]["last_seen_object_version_id"] == "v-4"
    v1, v2 = out["versions"]
    assert (v1["object_version_id"], v1["restorable"]) == ("v-1", True)
    assert "object_version_id" not in v2 and v2["restorable"] is False
    assert "s3_version_id" not in v1


def test_a_delete_marker_id_never_overwrites_the_object_version():
    """V9: a storage-status patch's version id is the marker's, under its own name."""
    from domain.models import PatchLocationRequest
    from domain.storage_service import location_updates_for_change

    req = PatchLocationRequest.model_validate(
        {"change": "storage-status", "status": "delete_marker", "objectVersionId": "dm-1"}
    )
    updates = location_updates_for_change(req)
    assert updates["delete_marker_version_id"] == "dm-1"
    assert "object_version_id" not in updates and "s3_version_id" not in updates


def test_the_version_listing_reports_the_retention_applied():
    from domain.versions import version_listing

    applied = {"max_versions": 5, "source": "s3_lifecycle"}
    out = version_listing({"current_version_id": "a", "version_retention": applied}, [], [])
    assert out["retention"] == applied
    assert "retention" not in version_listing({"current_version_id": "a"}, [], [])


# ---------------------------------------------------------------------------
# Pruning deletes MediaLake's own derivative bytes nothing else names
# ---------------------------------------------------------------------------

DERIVED = "ml-dev-derived-1234567-us-east-1"


class _NamedRepo:
    def __init__(self, named: set[str]) -> None:
        self.named = named

    def uris_named_on_asset(self, _tenant: str, _asset: str) -> set[str]:
        return set(self.named)


def _pruned(*locations: dict) -> dict:
    return {"version_id": "ver-1", "component_locations": list(locations)}


def _managed(key: str) -> dict:
    return {"uri": f"s3://{DERIVED}/{key}", "origin": "managed"}


def test_only_managed_derived_bytes_nothing_else_names_are_orphaned():
    from domain.versions import orphaned_managed_uris

    rows = [
        _pruned(
            _managed("a/proxy-v1.mp4"),
            _managed("a/shared-thumb.jpg"),
            # A customer object, even in a pruned row, is never a candidate.
            {"uri": "s3://customer-bucket/media/clip.mov", "origin": "connector"},
            # Managed, but not the Derived bucket (an original): pruning leaves it.
            {"uri": "s3://ml-dev-uploads-1234567-us-east-1/u/x.mov", "origin": "managed"},
        )
    ]
    # A later version still names the shared thumbnail.
    repo = _NamedRepo({f"s3://{DERIVED}/a/shared-thumb.jpg"})
    assert orphaned_managed_uris(
        repo, tenant_id="t", asset_id="a", pruned_rows=rows, managed_bucket=DERIVED
    ) == [f"s3://{DERIVED}/a/proxy-v1.mp4"]


def test_no_derived_bucket_configured_deletes_nothing():
    from domain.versions import orphaned_managed_uris

    rows = [_pruned(_managed("a/proxy-v1.mp4"))]
    assert (
        orphaned_managed_uris(
            _NamedRepo(set()), tenant_id="t", asset_id="a", pruned_rows=rows, managed_bucket=""
        )
        == []
    )


# ---------------------------------------------------------------------------
# Each version row lists what was produced from it, from the slots
# ---------------------------------------------------------------------------


def test_derivatives_are_grouped_by_the_source_version_slot_they_came_from():
    from domain.versions import derivatives_by_source_version, version_listing

    proxy = {
        "representation_id": "rep-proxy",
        "purposes": ["proxy/viewing"],
        "derived_from": {"representation_id": "rep-src"},
    }
    unrelated = {"representation_id": "rep-other", "derived_from": {"representation_id": "x"}}
    produced = derivatives_by_source_version(
        "rep-src",
        [proxy, unrelated],
        {
            "rep-proxy": [
                {"source_version_id": "ver-1", "rendered_at": "t1", "created_by_run_id": "run-1"},
                {"source_version_id": "ver-2", "rendered_at": "t2"},
            ],
            "rep-other": [{"source_version_id": "ver-1"}],
        },
    )
    assert produced == {
        "ver-1": [
            {
                "representation_id": "rep-proxy",
                "purposes": ["proxy/viewing"],
                "rendered_at": "t1",
                "run_id": "run-1",
            }
        ],
        "ver-2": [
            {
                "representation_id": "rep-proxy",
                "purposes": ["proxy/viewing"],
                "rendered_at": "t2",
                "run_id": None,
            }
        ],
    }
    out = version_listing(
        {"current_version_id": "ver-2"},
        [{"version_id": "ver-1", "order_key": "1#"}, {"version_id": "ver-2", "order_key": "2#"}],
        [],
        produced,
    )
    assert out["versions"][0]["derivatives"][0]["run_id"] == "run-1"
    assert out["current_detail"]["derivatives"][0]["rendered_at"] == "t2"
    # A version that produced nothing carries no key.
    bare = version_listing({"current_version_id": "x"}, [{"version_id": "x"}], [])
    assert "derivatives" not in bare["versions"][0]


def test_a_camelcase_lineage_pointer_is_not_a_derivative_link():
    """derived_from is stored snake_case; the one spelling is the only one read."""
    from domain.versions import derivatives_by_source_version

    proxy = {"representation_id": "rep-proxy", "derived_from": {"representationId": "rep-src"}}
    slots = {"rep-proxy": [{"source_version_id": "ver-1"}]}
    assert derivatives_by_source_version("rep-src", [proxy], slots) == {}


class _PruneRepo:
    def __init__(self, versions, reps, slots):
        self.versions = versions
        self.reps = reps
        self.slots = slots
        self.deleted_versions: list[str] = []
        self.deleted_slots: list[tuple[str, str]] = []

    def get_representation(self, _t, _a, _rep):
        return {"current_version_id": "ver-3"}

    def list_representation_versions(self, _t, _a, _rep):
        return self.versions

    def delete_representation_version(self, _t, _a, _rep, row):
        self.deleted_versions.append(row["version_id"])

    def list_representations(self, _t, _a):
        return self.reps

    def list_derivative_slots(self, _t, _a, rep_id):
        return self.slots.get(rep_id, [])

    def delete_derivative_slot(self, _t, _a, rep_id, source_version_id):
        self.deleted_slots.append((rep_id, source_version_id))

    def set_version_summary(self, _t, _a, _rep, summary, **_cond):
        self.summary = summary
        return True


def test_pruning_drops_the_slots_of_pruned_source_versions():
    from domain.versions import prune_source_versions

    repo = _PruneRepo(
        versions=[{"version_id": f"ver-{i}", "order_key": f"{i}#"} for i in (1, 2, 3)],
        reps=[{"representation_id": "rep-proxy", "derived_from": {"representation_id": "rep-src"}}],
        slots={
            "rep-proxy": [
                {"source_version_id": "ver-1"},
                {"source_version_id": "ver-3"},
            ]
        },
    )
    result = prune_source_versions(
        repo, tenant_id="t", asset_id="a", rep_id="rep-src", max_versions=2
    )
    assert result["pruned"] == ["ver-1"]
    assert result["derived"] == {"rep-proxy": ["ver-1"]}
    assert repo.deleted_versions == ["ver-1"]
    assert repo.deleted_slots == [("rep-proxy", "ver-1")]


def test_same_bytes_signal_reads_etags_and_comparable_checksums():
    from domain.registration import same_bytes_signal

    loc = {
        "e_tag": "abc",
        "native_checksums": [
            {"algorithm": "CRC32", "type": "FULL_OBJECT", "value": "x"},
            {"algorithm": "SHA256", "type": "COMPOSITE", "value": "s-2"},
        ],
    }

    def signal(e_tag=None, native=None):
        return same_bytes_signal(loc, incoming_e_tag=e_tag, incoming_native_checksums=native)

    assert signal(e_tag='"abc"') is True
    assert signal(native=[{"algorithm": "crc32", "type": "FULL_OBJECT", "value": "x"}]) is True
    assert signal(native=[{"algorithm": "CRC32", "type": "FULL_OBJECT", "value": "y"}]) is False
    assert signal(native=[{"algorithm": "SHA256", "type": "COMPOSITE", "value": "t-3"}]) is None
    # Another algorithm, or the same one as another checksum type, is not comparable.
    assert signal(native=[{"algorithm": "CRC32C", "type": "FULL_OBJECT", "value": "x"}]) is None
    assert signal(native=[{"algorithm": "CRC32", "type": "COMPOSITE", "value": "y"}]) is None
    assert signal(e_tag="other") is None


def test_a_hashless_version_is_held_until_the_adapter_computes_the_hash():
    hit = _hit("h-1", "v-1")
    held = registration_decision(
        location_hit=hit,
        hash_hits=[],
        object_tags={},
        incoming_hash=None,
        incoming_object_version_id="v-2",
    )
    assert held.decision is Decision.HASH_PENDING
    assert held.context["prior_object_version_id"] == "v-1"
    assert held.context["prior_hashed"] is True


def test_an_unversioned_hashless_overwrite_is_held_without_a_prior_object_version():
    held = registration_decision(
        location_hit=_hit("h-1", None),
        hash_hits=[],
        object_tags={},
        incoming_hash=None,
        bucket_versioned=False,
    )
    assert held.decision is Decision.HASH_PENDING
    assert held.context["prior_object_version_id"] is None


def test_a_version_whose_checksum_is_unavailable_is_kept_as_new_not_held():
    """A held event that came back without a hash is decided, never lost."""
    result = registration_decision(
        location_hit=_hit("h-1", "v-1"),
        hash_hits=[],
        object_tags={},
        incoming_hash=None,
        incoming_object_version_id="v-2",
        checksum_unavailable=True,
    )
    assert result.decision is Decision.NEW_VERSION


def test_an_unversioned_overwrite_whose_checksum_is_unavailable_is_a_no_op():
    result = registration_decision(
        location_hit=_hit("h-1", None),
        hash_hits=[],
        object_tags={},
        incoming_hash=None,
        bucket_versioned=False,
        checksum_unavailable=True,
    )
    assert result.decision is Decision.NO_OP


def test_a_hashed_incoming_version_is_never_held():
    result = registration_decision(
        location_hit=_hit("h-1", "v-1"),
        hash_hits=[],
        object_tags={},
        incoming_hash="h-1",
        incoming_object_version_id="v-2",
    )
    assert result.decision.value == "touched"


def test_location_fields_carry_the_etag_and_native_checksums():
    from domain.registration import location_version_fields

    fields = location_version_fields(
        None,
        object_version_id="v-1",
        sequencer=None,
        e_tag='"abc"',
        native_checksums=[{"algorithm": "crc32", "value": "x"}, {"algorithm": "SHA1"}],
    )
    assert fields["e_tag"] == "abc"
    assert fields["native_checksums"] == [
        {"algorithm": "CRC32", "type": "FULL_OBJECT", "value": "x"}
    ]


def test_location_fields_remember_object_versions_and_the_sequencer():
    from domain.registration import location_version_fields

    fields = location_version_fields(
        {"object_version_id": "v-1", "known_object_version_ids": ["v-0"], "last_sequencer": "0B"},
        object_version_id="v-2",
        sequencer="0C",
    )
    assert fields["object_version_id"] == "v-2"
    assert fields["known_object_version_ids"] == ["v-0", "v-1", "v-2"]
    assert fields["last_sequencer"] == "0C"
    assert "s3_version_id" not in fields


def test_an_older_sequencer_never_moves_last_sequencer_back():
    from domain.registration import location_version_fields

    fields = location_version_fields(
        {"object_version_id": "v-2", "last_sequencer": "0C"},
        object_version_id="v-1",
        sequencer="0A",
    )
    assert "last_sequencer" not in fields
    assert fields["object_version_id"] == "v-1"
    assert "v-2" in fields["known_object_version_ids"]

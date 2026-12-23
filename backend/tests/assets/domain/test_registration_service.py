from unittest.mock import MagicMock

import boto3
import pytest
from domain.events import AssetCreated, RepresentationRegistered
from domain.register_request import RegisterAssetRequest
from domain.registration_service import (
    asset_request_to_representation,
    intake_role,
    parse_derived_from,
    register_new_asset,
)
from domain.roles import component_id_for, location_id_for
from infra.repositories import AssetRepository
from infra.tree import assemble_tree
from moto import mock_aws

from tests.assets.location_helpers import wire_loc

_TABLE = "test-assets-table"


def _req():
    return RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/k.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "checksum": {"algorithm": "CRC64NVME", "value": "deadbeef"},
            "connectorId": "conn-1",
            "title": "Clip",
        }
    )


def test_representation_registered_event_shape():
    ev = RepresentationRegistered(
        asset_id="a1",
        tenant_id="t1",
        representation_id="rep-master",
        purposes=["master/preservation"],
        origin="ingest_run",
    )
    assert ev.source == "media-lake.assets"
    assert ev.detail_type == "RepresentationRegistered"
    assert ev.representation_id == "rep-master"


def test_asset_created_carries_origin():
    ev = AssetCreated(asset_id="a1", tenant_id="t1", origin="ingest_run")
    assert ev.origin == "ingest_run"


def test_representation_superseded_event_shape():
    from domain.events import RepresentationSuperseded

    ev = RepresentationSuperseded(
        asset_id="a1",
        tenant_id="t1",
        representation_id="rep-1",
        version_id="ver-2",
        previous_version_id="ver-1",
        content_hash="new",
        origin="connector_run",
    )
    assert ev.source == "media-lake.assets"
    assert ev.detail_type == "RepresentationSuperseded"
    assert ev.version_id == "ver-2" and ev.previous_version_id == "ver-1"


def test_component_location_added_event_shape():
    from domain.events import ComponentLocationAdded

    ev = ComponentLocationAdded(
        asset_id="a1",
        tenant_id="t1",
        representation_id="rep-1",
        component_id="comp-1",
        location_id="loc-1",
        uri="s3://b/k.mp4",
        origin="connector_run",
    )
    assert ev.source == "media-lake.assets"
    assert ev.detail_type == "ComponentLocationAdded"
    assert ev.location_id == "loc-1"
    assert ev.uri == "s3://b/k.mp4"


def test_duplicate_review_required_event_shape():
    from domain.events import DuplicateReviewRequired

    ev = DuplicateReviewRequired(
        asset_id="a-existing",
        tenant_id="t1",
        duplicate_of="REP#rep-1#COMP#comp-1",
        content_hash="deadbeef",
        candidate_uri="s3://b/copy.mp4",
        connector_id="conn-2",
    )
    assert ev.source == "media-lake.assets"
    assert ev.detail_type == "DuplicateReviewRequired"
    assert ev.duplicate_of == "REP#rep-1#COMP#comp-1"
    assert ev.connector_id == "conn-2"


def test_register_asset_request_accepts_camel_case_dedup_strategy():
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/k.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "dedupStrategy": "link_auto_accept",
        }
    )
    assert req.dedup_strategy == "link_auto_accept"


def test_register_asset_request_dedup_strategy_defaults_to_none():
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/k.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
        }
    )
    assert req.dedup_strategy is None


def test_register_new_asset_writes_four_axis_tree_and_returns_ids():
    repo = MagicMock()
    result = register_new_asset(repo, tenant_id="t1", req=_req(), user_id="u1")

    # The whole tree is minted in ONE atomic TransactWriteItems (mint_asset_atomic),
    # not four separate put_* calls, so the LOCPTR guard is written in the same transaction.
    repo.mint_asset_atomic.assert_called_once()
    repo.put_meta_core.assert_not_called()

    assert result["asset_id"]
    assert result["representation_id"]
    kw = repo.mint_asset_atomic.call_args.kwargs
    rep = kw["representation"]
    assert rep["purposes"] == ["source/original"]  # ingested original defaults to source_original
    assert result["purposes"] == ["source/original"]
    loc = kw["location"]
    assert loc["uri"] == "s3://b/k.mp4"
    core = kw["core"]
    assert core["status"] == "active"
    assert core["asset_type"] == "video"
    # The registered file is the asset's source file: its tags are the global metadata.
    assert core["source_representation_id"] == rep["representation_id"]
    assert core["source_representation_id"] == result["representation_id"]
    # The atomic mint targets the ingested storage_uri (the LOCPTR key).
    assert kw["uri"] == "s3://b/k.mp4"
    assert kw["provider"] == "s3"

    # Fix 3: verify the component dict carries the checksum (dedup pivot)
    comp = kw["component"]
    assert comp["content_hash"] == "deadbeef"


def test_register_new_asset_defaults_to_source_original_without_tag():
    """A connector-ingested asset with no purpose tag mints source_original."""
    repo = MagicMock()
    result = register_new_asset(repo, tenant_id="t1", req=_req(), user_id="u1")
    rep = repo.mint_asset_atomic.call_args.kwargs["representation"]
    assert rep["purposes"] == ["source/original"], (
        "ingested original must default to source_original, not 'source' or 'master'"
    )
    assert result["purposes"] == ["source/original"]


def test_register_new_asset_purpose_tag_override_still_works():
    """medialake-representation-purpose object tag overrides the source_original default."""
    repo = MagicMock()
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/proxy.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "objectTags": {"medialake-representation-purpose": "proxy/viewing"},
        }
    )
    result = register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    rep = repo.mint_asset_atomic.call_args.kwargs["representation"]
    assert rep["purposes"] == ["proxy/viewing"]
    assert result["purposes"] == ["proxy/viewing"]


def test_register_new_asset_uses_real_storage_class_from_intake():
    """The intake-supplied storageClass seeds BOTH the Location storage_class and the asset
    effective_storage_class (no longer hardcoded STANDARD)."""
    repo = MagicMock()
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/cold.mp4", storageClass="GLACIER_IR"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
        }
    )
    register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    core = repo.mint_asset_atomic.call_args.kwargs["core"]
    loc = repo.mint_asset_atomic.call_args.kwargs["location"]
    assert core["effective_storage_class"] == "GLACIER_IR"
    assert loc["storage_class"] == "GLACIER_IR"


def test_register_new_asset_defaults_storage_class_to_standard():
    """No storageClass on the wire -> STANDARD default (S3 omits StorageClass for STANDARD)."""
    repo = MagicMock()
    register_new_asset(repo, tenant_id="t1", req=_req(), user_id="u1")
    core = repo.mint_asset_atomic.call_args.kwargs["core"]
    loc = repo.mint_asset_atomic.call_args.kwargs["location"]
    assert core["effective_storage_class"] == "STANDARD"
    assert loc["storage_class"] == "STANDARD"


def test_register_new_asset_persists_size_bytes_on_representation():
    """The intake-supplied object size is stored on the representation, not the asset core."""
    repo = MagicMock()
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/clip.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "size": 4993598,
        }
    )
    register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    rep = repo.mint_asset_atomic.call_args.kwargs["representation"]
    assert rep["size_bytes"] == 4993598
    core = repo.mint_asset_atomic.call_args.kwargs["core"]
    assert "size_bytes" not in core  # size belongs to the representation, not the asset core


def test_register_new_asset_size_bytes_is_none_when_absent():
    """No intake size -> size_bytes is None (not 0), so the UI can omit it cleanly."""
    repo = MagicMock()
    register_new_asset(repo, tenant_id="t1", req=_req(), user_id="u1")
    rep = repo.mint_asset_atomic.call_args.kwargs["representation"]
    assert rep["size_bytes"] is None


def test_storage_location_in_maps_camel_case_storage_class():
    """Wire `storageClass` maps onto StorageLocationIn.storage_class."""
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/k.mp4", storageClass="INTELLIGENT_TIERING"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
        }
    )
    assert req.storage_location.storage_class == "INTELLIGENT_TIERING"


def test_declared_purpose_tag_overrides_neutral_source_default():
    """A producer's medialake-representation-purpose object tag sets the role;
    without it a first-seen object gets the neutral `source`, not an assumed `master`."""
    repo = MagicMock()
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/proxy.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "objectTags": {"medialake-representation-purpose": "proxy/viewing"},
        }
    )
    result = register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    rep = repo.mint_asset_atomic.call_args.kwargs["representation"]
    assert rep["purposes"] == ["proxy/viewing"]
    assert result["purposes"] == ["proxy/viewing"]


@pytest.fixture
def _real_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield ddb.Table(_TABLE)


def test_parse_derived_from_slash_form_extracts_asset_and_rep():
    result = parse_derived_from("a-src/rep-src")
    assert result == {"assetId": "a-src", "representationId": "rep-src"}


def test_parse_derived_from_no_slash_returns_rep_only():
    result = parse_derived_from("rep-only")
    assert result == {"representationId": "rep-only"}


def test_asset_request_to_representation_maps_fields():
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/thumb.jpg"),
            "classification": {"mediaType": "image", "format": "jpeg", "grouping": "standalone"},
            "checksum": {"algorithm": "CRC64NVME", "value": "checksum-xyz"},
            "connectorId": "conn-2",
        }
    )
    rep_req = asset_request_to_representation(req, purposes=["still/thumbnail"])
    assert rep_req.purposes == ["still/thumbnail"]
    assert rep_req.structure == "single_file"
    assert rep_req.technical == {"format": "jpeg"}
    assert rep_req.derived_from is None
    assert len(rep_req.components) == 1
    comp = rep_req.components[0]
    assert comp.kind == "image"
    assert comp.content_hash == "checksum-xyz"
    assert comp.format == "jpeg"
    assert len(comp.locations) == 1
    loc = comp.locations[0]
    assert loc.provider == "s3"
    assert loc.uri == "s3://b/thumb.jpg"


def test_asset_request_to_representation_carries_size_bytes():
    """The additive-representation path threads the intake size onto the request."""
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/proxy.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "size": 123456,
        }
    )
    rep_req = asset_request_to_representation(req, purposes=["proxy/viewing"])
    assert rep_req.size_bytes == 123456


def test_asset_request_to_representation_passes_derived_from():
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/proxy.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
        }
    )
    derived = {"assetId": "a-src", "representationId": "rep-src"}
    rep_req = asset_request_to_representation(req, purposes=["derived"], derived_from=derived)
    assert rep_req.derived_from.stored() == {"asset_id": "a-src", "representation_id": "rep-src"}
    assert rep_req.components[0].content_hash is None  # no checksum in req


def test_register_new_asset_reads_back_as_nested_tree(_real_table):
    # Reset the lazy module-level DynamoDB resource so the repository
    # creates a fresh boto3 resource inside the active moto context.
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None

    repo = AssetRepository(_TABLE)
    ids = register_new_asset(repo, tenant_id="t1", req=_req(), user_id="u1")

    rows = repo.get_asset_tree("t1", ids["asset_id"])
    tree = assemble_tree(rows)  # must NOT raise KeyError on the location row

    assert tree["asset_id"] == ids["asset_id"]
    rep = tree["representations"][0]
    assert rep["purposes"] == ["source/original"]
    comp = rep["components"][0]
    loc = comp["locations"][0]
    assert loc["uri"] == "s3://b/k.mp4"
    assert comp["content_hash"] == "deadbeef"


# ---------------------------------------------------------------------------
# intake_role — the slot a landed object occupies, from what intake can know
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("grouping", "media_type", "expected"),
    [
        ("standalone", "video", "primary"),
        ("package_root", "video", "manifest"),
        ("sequence_member", "image", "frames"),
        ("stream_manifest", "video", "manifest"),
        ("stream_segment", "video", "variant"),
    ],
)
def test_intake_role_is_fixed_by_the_grouping(grouping, media_type, expected):
    assert intake_role(grouping, media_type) == expected


@pytest.mark.parametrize(
    ("media_type", "expected"),
    [("video", "video"), ("audio", "audio")],
)
def test_a_package_members_slot_comes_from_its_essence_kind(media_type, expected):
    # A connector cannot tell which track a file is from the file alone, but it does
    # know what kind of essence it carries, so the slot is derived from that.
    assert intake_role("package_member", media_type) == expected


def test_an_unclassifiable_package_member_lands_in_data_not_a_guessed_track():
    # Asserting "video" for something intake could not classify would put essence in a
    # slot a later reader trusts. `data` claims nothing it cannot support.
    assert intake_role("package_member", "application") == "data"


def test_an_unknown_grouping_falls_back_to_primary():
    assert intake_role("something_new", "video") == "primary"


# ---------------------------------------------------------------------------
# Derived identity on the intake path
# ---------------------------------------------------------------------------


def test_intake_derives_the_component_and_location_ids_from_the_role_and_uri():
    # Same reason as the register path: a retried intake must re-derive the same ids
    # rather than appending a second component pointing at the same bytes.
    repo = MagicMock()
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/clip.mp4"),
            "classification": {
                "mediaType": "video",
                "format": "mp4",
                "grouping": "standalone",
            },
            "connectorId": "conn-1",
            "size": 4096,
        }
    )

    ids = register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")

    rep_id = ids["representation_id"]
    assert ids["component_id"] == component_id_for(rep_id, "primary")
    assert ids["location_id"] == location_id_for(ids["component_id"], "s3", "s3://b/clip.mp4")

    minted = repo.mint_asset_atomic.call_args.kwargs
    assert minted["component"]["role"] == "primary"
    # The landed object IS this component's essence, so the intake size is the
    # component's size — which keeps the representation total derivable.
    assert minted["component"]["size_bytes"] == 4096


def test_register_new_asset_mints_label_tags_as_descriptive_base():
    """Tags at registration (sample data's ``medialake-sample``) are base metadata."""
    repo = MagicMock()
    req = _req().model_copy(update={"tags": ["medialake-sample"]})
    register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    core = repo.mint_asset_atomic.call_args.kwargs["core"]
    assert "tags" not in core
    assert core["metadata"] == {"descriptive.base": {"tags": ["medialake-sample"]}}


def test_register_request_normalizes_tags_and_refuses_too_many():
    import pytest
    from pydantic import ValidationError

    body = _req().model_dump(by_alias=True)
    assert RegisterAssetRequest.model_validate({**body, "tags": ["B", " a", "b"]}).tags == [
        "a",
        "b",
    ]
    with pytest.raises(ValidationError):
        RegisterAssetRequest.model_validate({**body, "tags": [f"t{i}" for i in range(101)]})


def test_register_new_asset_without_tags_has_no_base_value():
    repo = MagicMock()
    register_new_asset(repo, tenant_id="t1", req=_req(), user_id="u1")
    assert "metadata" not in repo.mint_asset_atomic.call_args.kwargs["core"]

from unittest.mock import MagicMock, patch

import boto3
import pytest
from domain.register_request import RegisterAssetRequest
from domain.registration_service import register_new_asset
from domain.representation_request import ComponentIn, RegisterRepresentationRequest
from domain.representation_service import (
    _representation_content_hash,
    add_or_replace_component,
    register_representation,
    representation_size,
    restate_representation_size,
)
from domain.roles import RoleError, component_id_for, location_id_for
from domain.versions import summary_view
from infra.repositories import AssetRepository
from infra.tree import assemble_tree
from moto import mock_aws

from tests.assets.location_helpers import wire_loc


def _repo(existing: dict | None = None) -> MagicMock:
    """A repository double holding no prior representation unless one is given.

    register_representation now reads before writing, to decide create-vs-version. A bare
    MagicMock answers that read with a truthy mock, i.e. "a representation already exists
    whose stored hash is a Mock", so every fresh-registration test would take the
    content-changed branch. Passing `existing` is how a test asks for the re-registration
    path instead.
    """
    repo = MagicMock()
    repo.get_representation.return_value = existing
    return repo


def _req():
    return RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["proxy/editing"],
            "structure": "single_file",
            "technical": {"codec": "h264", "height": 720},
            "derivedFrom": {"representationId": "rep-master"},
            "producedBy": {"kind": "node_run", "nodeRunId": "nr-1"},
            "components": [
                {
                    "kind": "video",
                    "contentHash": "h1",
                    "locations": [wire_loc("s3://p/720.mp4")],
                }
            ],
        }
    )


def test_register_representation_writes_rep_component_location():
    repo = _repo()
    result = register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")

    repo.put_representation.assert_called_once()
    repo.put_component.assert_called_once()
    repo.put_location.assert_called_once()

    rep = repo.put_representation.call_args.args[2]
    assert rep["purposes"] == ["proxy/editing"]
    assert rep["derived_from"] == {"representation_id": "rep-master"}
    assert rep["produced_by"]["node_run_id"] == "nr-1"
    assert "version" not in rep
    # The first registration writes the representation's one version row, and META names it.
    repo.put_representation_version.assert_called_once()
    row = repo.put_representation_version.call_args.args[3]
    assert len(row["version_id"]) == 26
    assert row["order_key"]
    assert rep["current_version_id"] == row["version_id"]
    assert result["version_id"] == row["version_id"]
    assert result["created"] is True
    assert result["superseded_from"] is None
    assert result["overtaken"] is False
    assert result["source_version_id"] is None

    comp = repo.put_component.call_args.args[3]
    assert comp["content_hash"] == "h1"
    loc = repo.put_location.call_args.args[4]
    assert loc["uri"] == "s3://p/720.mp4"

    assert result["representation_id"]
    # Self-describing component records, so a consumer can label them without
    # re-reading the asset tree.
    assert len(result["components"]) == 1
    assert result["components"][0]["kind"] == "video"


def test_a_first_registration_refreshes_the_version_summary_after_its_row():
    repo = _repo()
    with patch("domain.representation_service.refresh_version_summary") as refresh:
        refresh.side_effect = lambda *a, **k: repo.put_representation_version.assert_called_once()
        register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")
    refresh.assert_called_once()
    assert refresh.call_args.args == (repo,)
    assert refresh.call_args.kwargs["asset_id"] == "a1"


def test_register_with_pipeline_run_stamps_created_by_run_id():
    """The first version of a run-produced rep names its execution."""
    repo = _repo()
    req = RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "technical": {},
            "producedBy": {"kind": "node_run", "pipelineRunId": "run-b2f7", "nodeRunId": "nr-1"},
            "components": [],
        }
    )
    register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")
    rep = repo.put_representation.call_args.args[2]
    assert rep["created_by_run_id"] == "run-b2f7"
    assert repo.put_representation_version.call_args.args[3]["created_by_run_id"] == "run-b2f7"


def test_register_without_pipeline_run_has_no_attribution():
    repo = _repo()
    register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")
    rep = repo.put_representation.call_args.args[2]
    assert "created_by_run_id" not in rep  # node_run without pipeline_run_id


def test_client_supplied_representation_id_is_honored():
    """A client-supplied representation_id is used verbatim (identity-addressed
    producers need the id before writing the object key); absent → generated."""
    repo = _repo()
    req = RegisterRepresentationRequest.model_validate(
        {
            "representationId": "rep-fixed123",
            "purposes": ["proxy/viewing"],
            "components": [{"kind": "video", "locations": [wire_loc("s3://d/p.mp4")]}],
        }
    )
    result = register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")
    assert result["representation_id"] == "rep-fixed123"
    assert repo.put_representation.call_args.args[2]["representation_id"] == "rep-fixed123"


def test_generated_representation_id_when_not_supplied():
    repo = _repo()
    result = register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")
    assert result["representation_id"].startswith("rep-")


def test_location_origin_defaults_to_connector():
    repo = _repo()
    register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")
    loc = repo.put_location.call_args.args[4]
    assert loc["origin"] == "connector"


def test_managed_origin_is_persisted_for_derived_bytes():
    """A generated proxy in the Derived bucket registers with origin=managed so
    the resolver serves it via CloudFront."""
    repo = _repo()
    req = RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "components": [
                {
                    "kind": "video",
                    "locations": [
                        wire_loc(
                            "s3://ml2-dev-derived-x/tenant/t1/assets/a1/representations/rep-1/v1/proxy.mp4",
                            "managed:derived",
                        )
                    ],
                }
            ],
        }
    )
    register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")
    loc = repo.put_location.call_args.args[4]
    assert loc["origin"] == "managed"


def test_register_representation_without_derived_from_or_produced_by():
    repo = _repo()
    req = RegisterRepresentationRequest.model_validate(
        {"purposes": ["still/thumbnail"], "components": []}
    )
    result = register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")
    rep = repo.put_representation.call_args.args[2]
    assert "derived_from" not in rep
    assert "produced_by" not in rep
    repo.put_component.assert_not_called()
    assert result["components"] == []


# ============================================================================
# Integration Test: Register Asset + Add Proxy via DynamoDB (moto-backed)
# ============================================================================

_TABLE = "test-assets-table"


@pytest.fixture
def _real_table():
    """Create a real DynamoDB table via moto for integration testing."""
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


def _asset_req():
    """Factory for a RegisterAssetRequest (untagged -> `source_original` representation)."""
    return RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://m/master.mxf"),
            "classification": {"mediaType": "video", "format": "mxf", "grouping": "standalone"},
            "checksum": {"algorithm": "CRC64NVME", "value": "master-hash"},
            "connectorId": "c1",
        }
    )


def test_source_plus_added_proxy_both_appear_in_tree(_real_table):
    """Integration: register an asset (untagged → `source_original` default)
    + add an editing_proxy, then read both back via the tree."""
    import infra.repositories as _repo_mod

    # Reset the lazy DynamoDB resource so it picks up the moto-patched version
    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)

    # Register the source asset — untagged, so it gets the `source_original`
    # purpose (not an assumed `master`; the file is even named master.mxf,
    # proving role is not inferred from the filename).
    ids = register_new_asset(repo, tenant_id="t1", req=_asset_req(), user_id="u1")

    # Add an editing_proxy representation
    register_representation(
        repo, tenant_id="t1", asset_id=ids["asset_id"], req=_req(), user_id="u1"
    )

    # Read the full tree
    tree = assemble_tree(repo.get_asset_tree("t1", ids["asset_id"]))

    # Both source_original and editing_proxy should appear
    purposes = {p for rep in tree["representations"] for p in rep["purposes"]}
    assert "source/original" in purposes, (
        "source_original (neutral intake default) purpose missing from tree"
    )
    assert "proxy/editing" in purposes, "editing_proxy purpose missing from tree"
    assert len(tree["representations"]) == 2, (
        f"expected 2 representations, got {len(tree['representations'])}"
    )


# ---------------------------------------------------------------------------
# Derived component identity — the reason a retry is a no-op
# ---------------------------------------------------------------------------


def _rep_req(purposes=("proxy/viewing",), structure="single_file", components=()):
    return RegisterRepresentationRequest.model_validate(
        {
            "purposes": list(purposes),
            "structure": structure,
            "representationId": "rep-fixed",
            "components": list(components),
        }
    )


def _comp(role=None, *, kind="video", uri="s3://b/k.mp4", size=None, extra=None):
    body = {"kind": kind, "locations": [wire_loc(uri)]}
    if role is not None:
        body["role"] = role
    if size is not None:
        body["sizeBytes"] = size
    body.update(extra or {})
    return body


def test_a_components_id_is_derived_from_its_role():
    repo = _repo()
    result = register_representation(
        repo,
        tenant_id="t1",
        asset_id="a1",
        req=_rep_req(components=[_comp("primary")]),
        user_id="u1",
    )
    assert result["components"][0]["component_id"] == component_id_for("rep-fixed", "primary")


def test_registering_the_same_representation_twice_derives_the_same_component_ids():
    # This is the whole point: an interrupted or redelivered run re-derives the same
    # component instead of appending a second one pointing at the same bytes.
    first = register_representation(
        _repo(),
        tenant_id="t1",
        asset_id="a1",
        req=_rep_req(components=[_comp("primary")]),
        user_id="u1",
    )
    second = register_representation(
        _repo(),
        tenant_id="t1",
        asset_id="a1",
        req=_rep_req(components=[_comp("primary")]),
        user_id="u1",
    )
    assert first["components"][0]["component_id"] == second["components"][0]["component_id"]


def test_location_ids_are_derived_too():
    repo = _repo()
    register_representation(
        repo,
        tenant_id="t1",
        asset_id="a1",
        req=_rep_req(components=[_comp("primary", uri="s3://b/k.mp4")]),
        user_id="u1",
    )
    comp_id = component_id_for("rep-fixed", "primary")
    loc = repo.put_location.call_args.args[4]
    assert loc["location_id"] == location_id_for(comp_id, "s3", "s3://b/k.mp4")


# ---------------------------------------------------------------------------
# Role validation at registration
# ---------------------------------------------------------------------------


def test_a_single_file_component_may_omit_its_role():
    # One legal slot means "primary" is derived from the structure, not guessed.
    repo = _repo()
    result = register_representation(
        repo, tenant_id="t1", asset_id="a1", req=_rep_req(components=[_comp()]), user_id="u1"
    )
    assert result["components"][0]["role"] == "primary"


def test_a_package_component_must_declare_its_role():
    with pytest.raises(RoleError, match="must declare a role"):
        register_representation(
            MagicMock(),
            tenant_id="t1",
            asset_id="a1",
            req=_rep_req(structure="multi_track_package", components=[_comp(kind="audio")]),
            user_id="u1",
        )


def test_a_slot_illegal_for_the_structure_is_refused():
    with pytest.raises(RoleError, match="not legal"):
        register_representation(
            MagicMock(),
            tenant_id="t1",
            asset_id="a1",
            req=_rep_req(components=[_comp("video")]),
            user_id="u1",
        )


def test_two_components_claiming_one_role_are_refused():
    # A role is a slot and a slot holds one component. Allowing this would mean the
    # two derive the same id, so the second would silently overwrite the first.
    with pytest.raises(RoleError, match="same role"):
        register_representation(
            MagicMock(),
            tenant_id="t1",
            asset_id="a1",
            req=_rep_req(
                structure="multi_track_package",
                components=[
                    _comp("audio.dialogue", kind="audio", uri="s3://b/a.wav"),
                    _comp("audio.dialogue", kind="audio", uri="s3://b/b.wav"),
                ],
            ),
            user_id="u1",
        )


def test_two_discriminators_of_one_slot_are_distinct_components():
    result = register_representation(
        _repo(),
        tenant_id="t1",
        asset_id="a1",
        req=_rep_req(
            structure="multi_track_package",
            components=[
                _comp("audio.dialogue", kind="audio", uri="s3://b/d.wav"),
                _comp("audio.music", kind="audio", uri="s3://b/m.wav"),
            ],
        ),
        user_id="u1",
    )
    ids = {c["component_id"] for c in result["components"]}
    assert len(ids) == 2


def test_nothing_is_written_when_a_role_is_bad():
    # Components are built before the representation is written, so a bad role fails
    # the whole call rather than leaving a representation with no usable components.
    repo = MagicMock()
    with pytest.raises(RoleError):
        register_representation(
            repo,
            tenant_id="t1",
            asset_id="a1",
            req=_rep_req(components=[_comp("manifest")]),
            user_id="u1",
        )
    repo.put_representation.assert_not_called()
    repo.put_component.assert_not_called()


# ---------------------------------------------------------------------------
# Size is derived from the components, never stored-once
# ---------------------------------------------------------------------------


def test_representation_size_is_the_sum_of_its_components():
    assert representation_size([{"size_bytes": 10}, {"size_bytes": 5}]) == 15


def test_representation_size_is_unknown_when_any_component_is_unknown():
    # A partial sum is a wrong number wearing the authority of a right one: an
    # undercount cannot be told apart from a small asset. "We do not know" can be.
    assert representation_size([{"size_bytes": 10}, {"size_bytes": None}]) is None


def test_representation_size_of_nothing_is_unknown():
    assert representation_size([]) is None


def test_register_derives_the_representation_size_from_its_components():
    repo = _repo()
    register_representation(
        repo,
        tenant_id="t1",
        asset_id="a1",
        req=_rep_req(
            structure="multi_track_package",
            components=[
                _comp("manifest", kind="manifest", uri="s3://b/i.m3u8", size=100),
                _comp("audio.dialogue", kind="audio", uri="s3://b/a.wav", size=250),
            ],
        ),
        user_id="u1",
    )
    assert repo.put_representation.call_args.args[2]["size_bytes"] == 350


# ---------------------------------------------------------------------------
# The size a producer measured — carried by a lone component
# ---------------------------------------------------------------------------


def _measured_req(*, size, components, structure="single_file"):
    """A pipeline registration: the size the producer measured, on the request only."""
    return RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["analysis/audio"],
            "structure": structure,
            "representationId": "rep-fixed",
            "sizeBytes": size,
            "components": list(components),
        }
    )


def _wav(role=None, *, size=None, content_hash="h-wav", uri="s3://d/normalized.wav"):
    return _comp(
        role,
        kind="audio",
        uri=uri,
        size=size,
        extra={"contentHash": content_hash, "checksumAlgorithm": "SHA256"},
    )


def _register(repo, req):
    return register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")


def test_a_lone_component_carries_the_size_the_producer_measured():
    # Every pipeline registration has this shape: the node measured the object it wrote
    # and sent the number once, on the request, beside a component that reports none.
    # Before, the representation recorded no size at all.
    repo = _repo()
    _register(repo, _measured_req(size=2651982, components=[_wav()]))

    assert repo.put_representation.call_args.args[2]["size_bytes"] == 2651982
    # On the component too, so a later component add/remove re-derives the same total.
    assert repo.put_component.call_args.args[3]["size_bytes"] == 2651982


def test_a_size_the_component_reports_itself_is_not_overridden():
    repo = _repo()
    _register(repo, _measured_req(size=999, components=[_wav(size=1000)]))

    assert repo.put_component.call_args.args[3]["size_bytes"] == 1000
    assert repo.put_representation.call_args.args[2]["size_bytes"] == 1000


def test_a_measured_total_is_never_apportioned_across_components():
    # Which share of the total belongs to which track cannot be known, and a guessed split
    # is a wrong number on every component. The total stays unknown until each component
    # reports its own size.
    repo = _repo()
    _register(
        repo,
        _measured_req(
            size=350,
            structure="multi_track_package",
            components=[
                _comp("manifest", kind="manifest", uri="s3://b/i.m3u8"),
                _comp("audio.dialogue", kind="audio", uri="s3://b/a.wav"),
            ],
        ),
    )

    assert repo.put_representation.call_args.args[2].get("size_bytes") is None
    assert all(c.args[3]["size_bytes"] is None for c in repo.put_component.call_args_list)


def test_a_re_registration_records_the_size_the_representation_was_created_without():
    # A representation made before sizes reached the catalog gains one on its next run.
    # Same bytes, so the number is a fact about the current version: no version bump.
    req = _measured_req(size=2651982, components=[_wav()])
    repo = _repo(
        {
            "representation_id": "rep-fixed",
            "current_version_id": "ver-3",
            "content_hash": _representation_content_hash(req.components),
        }
    )

    result = _register(repo, req)

    assert result["superseded_from"] is None
    assert result["version_id"] == "ver-3"
    assert result["created"] is False
    repo.supersede_representation.assert_not_called()
    repo.update_representation.assert_called_once_with(
        "t1", "a1", "rep-fixed", {"size_bytes": 2651982}
    )


def test_a_known_size_is_left_alone_by_a_re_registration():
    req = _measured_req(size=2651982, components=[_wav()])
    repo = _repo(
        {
            "representation_id": "rep-fixed",
            "current_version_id": "ver-1",
            "content_hash": _representation_content_hash(req.components),
            "size_bytes": 2651982,
        }
    )

    _register(repo, req)

    repo.update_representation.assert_not_called()


def test_an_unknown_size_is_not_written_by_a_re_registration():
    # A producer that measured nothing leaves the row as it was rather than writing a null.
    req = _measured_req(size=None, components=[_wav()])
    repo = _repo(
        {
            "representation_id": "rep-fixed",
            "current_version_id": "ver-1",
            "content_hash": _representation_content_hash(req.components),
        }
    )

    _register(repo, req)

    repo.update_representation.assert_not_called()


def test_adopting_the_first_hash_records_the_size_as_well():
    req = _measured_req(size=2651982, components=[_wav()])
    repo = _repo({"representation_id": "rep-fixed", "current_version_id": "ver-1"})

    _register(repo, req)

    assert [c.args[3] for c in repo.update_representation.call_args_list] == [
        {
            "content_hash": _representation_content_hash(req.components),
            "checksum_algorithm": "SHA256",
        },
        {"size_bytes": 2651982},
    ]


def test_a_supersede_stamps_the_measured_size_on_the_new_version():
    repo = _repo(
        {
            "representation_id": "rep-fixed",
            "current_version_id": "ver-1",
            "content_hash": "the-previous-render",
            "size_bytes": 2651982,
        }
    )
    repo.get_representation_version.return_value = {"version_id": "ver-1", "order_key": "1#"}
    repo.get_representation_subtree.return_value = []

    result = _register(repo, _measured_req(size=2700000, components=[_wav(content_hash="h-new")]))

    assert result["superseded_from"] == "ver-1"
    assert result["version_id"] != "ver-1"
    assert repo.supersede_representation.call_args.kwargs["new_row"]["size_bytes"] == 2700000
    assert repo.supersede_representation.call_args.kwargs["new_meta"]["size_bytes"] == 2700000
    # A META row from before the version-set revision existed counts as revision 0.
    assert repo.supersede_representation.call_args.kwargs["expected_versions_rev"] == 0
    repo.update_representation.assert_not_called()


def test_a_package_re_registration_derives_its_missing_size_from_the_stored_components():
    # A node may have added a stem since the package was registered, and the request names
    # only what this run wrote: the sum comes from the stored rows, as a restate's does.
    req = _measured_req(
        size=None,
        structure="multi_track_package",
        components=[
            _comp(
                "manifest",
                kind="manifest",
                uri="s3://b/i.m3u8",
                size=100,
                extra={"contentHash": "h-m", "checksumAlgorithm": "SHA256"},
            )
        ],
    )
    repo = _repo(
        {
            "representation_id": "rep-fixed",
            "current_version_id": "ver-1",
            "content_hash": _representation_content_hash(req.components),
        }
    )
    repo.get_components.return_value = [{"size_bytes": 100}, {"size_bytes": 250}]

    _register(repo, req)

    repo.update_representation.assert_called_once_with("t1", "a1", "rep-fixed", {"size_bytes": 350})


def test_a_measured_size_reaches_the_asset_tree(_real_table):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)
    ids = register_new_asset(repo, tenant_id="t1", req=_asset_req(), user_id="u1")

    register_representation(
        repo,
        tenant_id="t1",
        asset_id=ids["asset_id"],
        req=_measured_req(size=2651982, components=[_wav()]),
        user_id="u1",
    )

    tree = assemble_tree(repo.get_asset_tree("t1", ids["asset_id"]))
    wav = next(r for r in tree["representations"] if "analysis/audio" in r["purposes"])
    assert wav["size_bytes"] == 2651982


# ---------------------------------------------------------------------------
# add_or_replace_component — an upsert, and the size it restates
# ---------------------------------------------------------------------------


def _add(repo, *, role, structure="multi_track_package", size=None, uri="s3://b/a.wav"):
    return add_or_replace_component(
        repo,
        tenant_id="t1",
        asset_id="a1",
        representation_id="rep-fixed",
        structure=structure,
        comp_in=ComponentIn.model_validate(_comp(role, kind="audio", uri=uri, size=size)),
    )


def test_adding_a_component_reports_the_role_and_derived_id():
    repo = MagicMock()
    repo.get_component.return_value = None
    repo.get_components.return_value = [{"size_bytes": 5}]

    written = _add(repo, role="audio.dialogue")

    assert written["component_id"] == component_id_for("rep-fixed", "audio.dialogue")
    assert written["role"] == "audio.dialogue"
    assert written["replaced"] is False


def test_writing_the_same_role_again_is_a_replace_not_a_second_component():
    # The bug this fixes: a `comp-{random}` per call duplicated a stem or caption
    # track on every retry, and nothing errored.
    repo = MagicMock()
    repo.get_component.return_value = {"component_id": "comp-existing"}
    repo.get_components.return_value = [{"size_bytes": 5}]

    written = _add(repo, role="audio.dialogue")

    assert written["replaced"] is True
    assert repo.put_component.call_count == 1


def test_adding_a_component_restates_the_representation_size():
    repo = MagicMock()
    repo.get_component.return_value = None
    repo.get_components.return_value = [{"size_bytes": 100}, {"size_bytes": 250}]

    written = _add(repo, role="audio.dialogue", size=250)

    assert written["size_bytes"] == 350
    updates = repo.update_representation.call_args.args[3]
    assert updates == {"size_bytes": 350}


def test_a_component_of_unknown_size_makes_the_total_unknown():
    repo = MagicMock()
    repo.get_component.return_value = None
    repo.get_components.return_value = [{"size_bytes": 100}, {"size_bytes": None}]

    assert _add(repo, role="audio.dialogue")["size_bytes"] is None


def test_adding_a_slot_illegal_for_the_structure_is_refused():
    repo = MagicMock()
    repo.get_component.return_value = None
    with pytest.raises(RoleError, match="not legal"):
        _add(repo, role="video", structure="single_file")
    repo.put_component.assert_not_called()


def test_restate_size_is_callable_on_its_own_for_the_remove_path():
    repo = MagicMock()
    repo.get_components.return_value = [{"size_bytes": 7}]
    assert (
        restate_representation_size(
            repo, tenant_id="t1", asset_id="a1", representation_id="rep-fixed"
        )
        == 7
    )


def test_supersede_captures_old_metadata_before_replacing_incoming_values():
    """The prior version row describes old bytes; live META describes the incoming generation."""
    req = RegisterRepresentationRequest.model_validate(
        {
            "representationId": "rep-fixed",
            "purposes": ["text/transcript"],
            "technical": {"mediaType": "text", "schema": "new"},
            "derivedFrom": {"representationId": "rep-speech", "versionId": "sv-7"},
            "components": [
                {
                    "kind": "text",
                    "contentHash": "b" * 64,
                    "checksumAlgorithm": "SHA256",
                    "locations": [wire_loc("s3://derived/transcript-new.json")],
                }
            ],
        }
    )
    old = {
        "representation_id": "rep-fixed",
        "asset_id": "a1",
        "purposes": ["text/transcript"],
        "structure": "single_file",
        "current_version_id": "ver-3",
        "technical": {"mediaType": "text", "schema": "old"},
        "derived_from": {"representation_id": "rep-speech", "version_id": "sv-6"},
        "content_hash": "old-digest",
    }
    repo = _repo(old)
    repo.get_representation_version.return_value = {
        **old,
        "version_id": "ver-3",
        "order_key": "3#",
    }
    repo.get_representation_subtree.return_value = []

    register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")

    kwargs = repo.supersede_representation.call_args.kwargs
    assert kwargs["prior_version_id"] == "ver-3"
    assert kwargs["prior_row"]["technical"]["schema"] == "old"
    assert kwargs["prior_row"]["derived_from"]["version_id"] == "sv-6"
    assert kwargs["new_meta"]["technical"] == {"mediaType": "text", "schema": "new"}
    assert kwargs["new_meta"]["derived_from"] == {
        "representation_id": "rep-speech",
        "version_id": "sv-7",
    }
    assert kwargs["new_meta"]["content_hash"] == _representation_content_hash(req.components)
    assert kwargs["new_meta"]["current_version_id"] == kwargs["new_row"]["version_id"]


def test_derived_from_is_the_one_spelling_with_an_optional_version_id():
    req = RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["proxy/viewing"],
            "derivedFrom": {"representationId": "rep-src", "versionId": "sv-1", "assetId": "a9"},
        }
    )
    assert req.derived_from.stored() == {
        "representation_id": "rep-src",
        "version_id": "sv-1",
        "asset_id": "a9",
    }
    bare = RegisterRepresentationRequest.model_validate(
        {"purposes": ["proxy/viewing"], "derivedFrom": {"representationId": "rep-src"}}
    )
    assert bare.derived_from.stored() == {"representation_id": "rep-src"}
    with pytest.raises(ValueError):  # noqa: PT011
        RegisterRepresentationRequest.model_validate(
            {"purposes": ["proxy/viewing"], "derivedFrom": {"versionId": "sv-1"}}
        )


def test_a_first_registration_with_a_source_version_records_freshness_and_its_slot():
    repo = _repo()
    repo.get_representation_subtree.return_value = []
    req = RegisterRepresentationRequest.model_validate(
        {
            "representationId": "rep-proxy",
            "purposes": ["proxy/viewing"],
            "derivedFrom": {"representationId": "rep-src", "versionId": "sv-1"},
            "producedBy": {"kind": "node_run", "pipelineRunId": "run-1"},
            "components": [
                {"kind": "video", "contentHash": "p1", "locations": [wire_loc("s3://d/p1.mp4")]}
            ],
        }
    )
    result = _register(repo, req)

    rep = repo.put_representation.call_args.args[2]
    assert rep["freshness"] == {"source_version_id": "sv-1"}
    assert result["source_version_id"] == "sv-1"
    assert result["overtaken"] is False
    slot = repo.put_derivative_slot.call_args.args[3]
    assert slot["source_version_id"] == "sv-1"
    assert slot["created_by_run_id"] == "run-1"
    assert slot["content_hash"] == _representation_content_hash(req.components)


def test_an_overtaken_render_writes_its_slot_and_does_not_supersede():
    """A render for an older source version (by order key) never becomes current."""
    req = RegisterRepresentationRequest.model_validate(
        {
            "representationId": "rep-proxy",
            "purposes": ["proxy/viewing"],
            "derivedFrom": {"representationId": "rep-src", "versionId": "sv-1"},
            "components": [
                {
                    "kind": "video",
                    "contentHash": "p1-late",
                    "locations": [wire_loc("s3://d/p1-late.mp4")],
                }
            ],
        }
    )
    repo = _repo(
        {
            "representation_id": "rep-proxy",
            "current_version_id": "ver-2",
            "content_hash": "serving-hash",
            "freshness": {"source_version_id": "sv-2"},
        }
    )
    repo.list_representation_versions.return_value = [
        {"version_id": "sv-2", "order_key": "2#"},
        {"version_id": "sv-1", "order_key": "1#"},
    ]

    result = _register(repo, req)

    assert result["overtaken"] is True
    assert result["superseded_from"] is None
    assert result["source_version_id"] == "sv-1"
    repo.supersede_representation.assert_not_called()
    repo.update_representation.assert_not_called()
    repo.update_representation_version.assert_not_called()
    slot = repo.put_derivative_slot.call_args.args[3]
    assert slot["source_version_id"] == "sv-1"
    assert slot["content_hash"] == _representation_content_hash(req.components)
    assert slot["component_locations"][0]["uri"] == "s3://d/p1-late.mp4"


def test_a_render_for_a_newer_source_version_supersedes():
    req = RegisterRepresentationRequest.model_validate(
        {
            "representationId": "rep-proxy",
            "purposes": ["proxy/viewing"],
            "derivedFrom": {"representationId": "rep-src", "versionId": "sv-2"},
            "components": [
                {"kind": "video", "contentHash": "p2", "locations": [wire_loc("s3://d/p2.mp4")]}
            ],
        }
    )
    old = {
        "representation_id": "rep-proxy",
        "current_version_id": "ver-1",
        "content_hash": "p1-old",
        "freshness": {"source_version_id": "sv-1"},
    }
    repo = _repo(old)
    repo.get_representation_version.return_value = {"version_id": "ver-1", "order_key": "1#"}
    repo.get_representation_subtree.return_value = []
    repo.list_representation_versions.return_value = [
        {"version_id": "sv-1", "order_key": "1#"},
        {"version_id": "sv-2", "order_key": "2#"},
    ]

    result = _register(repo, req)

    assert result["overtaken"] is False
    assert result["superseded_from"] == "ver-1"
    assert result["source_version_id"] == "sv-2"
    assert repo.put_derivative_slot.call_args.args[3]["source_version_id"] == "sv-2"
    # The derivative's freshness follows the source version it now serves.
    assert repo.update_representation.call_args.args[3]["freshness"]["source_version_id"] == "sv-2"


def test_reclassify_returns_the_current_version_id_without_a_new_version():
    from domain.representation_service import reclassify_representation

    repo = MagicMock()
    repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "purposes": ["proxy/viewing"],
        "current_version_id": "ver-9",
        "status": "active",
    }
    out = reclassify_representation(
        "a1", "rep-1", add_purposes=["proxy/editing"], tenant_id="t1", repo=repo
    )
    assert out["version_id"] == "ver-9"
    assert "proxy/editing" in out["purposes"]
    repo.supersede_representation.assert_not_called()
    repo.put_representation_version.assert_not_called()


# ---------------------------------------------------------------------------
# Derivative slots
# ---------------------------------------------------------------------------

#: Far in the future, so a source version registered with it sorts after any version
#: stamped with the real clock.
_LATER = "2999-01-01T00:00:00Z"


def _proxy_req(source_version_id: str, content_hash: str):
    return RegisterRepresentationRequest.model_validate(
        {
            "representationId": "rep-proxy",
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "derivedFrom": {"representationId": "rep-src", "versionId": source_version_id},
            "components": [
                {
                    "kind": "video",
                    "contentHash": content_hash,
                    "locations": [wire_loc(f"s3://d/proxy-{content_hash}.mp4")],
                }
            ],
        }
    )


def _source_with_two_versions(repo):
    """An asset whose source representation ``rep-src`` has two versions; returns their ids."""
    from domain.versions import supersede_representation

    ids = register_new_asset(repo, tenant_id="t1", req=_asset_req(), user_id="u1")
    asset_id, src = ids["asset_id"], ids["representation_id"]
    # The proxies below name the representation by the id the tests use.
    first = repo.get_representation("t1", asset_id, src)["current_version_id"]
    out = supersede_representation(
        repo,
        tenant_id="t1",
        asset_id=asset_id,
        rep_id=src,
        new_content_hash="src-2",
        origin="connector_run",
        user_id="u1",
        object_modified_at=_LATER,
    )
    return asset_id, src, first, out["to_version_id"]


def _proxy_for(src, source_version_id, content_hash):
    req = _proxy_req(source_version_id, content_hash)
    req.derived_from.representation_id = src
    return req


def test_a_derivative_writes_a_version_row_and_one_slot_per_source_version(_real_table):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)
    asset_id, src, v1, v2 = _source_with_two_versions(repo)

    first = register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_proxy_for(src, v1, "p1"), user_id="u1"
    )
    meta = repo.get_representation("t1", asset_id, "rep-proxy")
    assert meta["freshness"] == {"source_version_id": v1}
    assert meta["derived_from"] == {"representation_id": src, "version_id": v1}
    assert meta["current_version_id"] == first["version_id"]
    rows = repo.list_representation_versions("t1", asset_id, "rep-proxy")
    assert [r["version_id"] for r in rows] == [first["version_id"]]
    assert summary_view(meta) == {"current_label": "v1", "version_count": 1}
    assert [
        s["source_version_id"] for s in repo.list_derivative_slots("t1", asset_id, "rep-proxy")
    ] == [v1]

    out = register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_proxy_for(src, v2, "p2"), user_id="u1"
    )
    assert out["superseded_from"] == first["version_id"]
    assert out["version_id"] != first["version_id"]
    assert out["overtaken"] is False
    meta = repo.get_representation("t1", asset_id, "rep-proxy")
    assert meta["freshness"]["source_version_id"] == v2
    assert meta["current_version_id"] == out["version_id"]
    assert summary_view(meta) == {"current_label": "v2", "version_count": 2}
    slots = {
        s["source_version_id"]: s for s in repo.list_derivative_slots("t1", asset_id, "rep-proxy")
    }
    assert set(slots) == {v1, v2}
    assert slots[v1]["component_locations"][0]["uri"] == "s3://d/proxy-p1.mp4"
    assert slots[v2]["component_locations"][0]["uri"] == "s3://d/proxy-p2.mp4"


def test_a_late_render_for_an_older_source_version_fills_its_slot_only(_real_table):
    import infra.repositories as _repo_mod
    from domain.versions import current_slot, derivatives_by_source_version

    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)
    asset_id, src, v1, v2 = _source_with_two_versions(repo)

    register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_proxy_for(src, v2, "p2"), user_id="u1"
    )
    before = repo.get_representation("t1", asset_id, "rep-proxy")
    late = register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_proxy_for(src, v1, "p1-late"), user_id="u1"
    )

    assert late["overtaken"] is True
    assert late["superseded_from"] is None
    after = repo.get_representation("t1", asset_id, "rep-proxy")
    assert after["current_version_id"] == before["current_version_id"]
    assert after["content_hash"] == before["content_hash"]
    assert after["freshness"] == {"source_version_id": v2}
    assert len(repo.list_representation_versions("t1", asset_id, "rep-proxy")) == 1

    slots = repo.list_derivative_slots("t1", asset_id, "rep-proxy")
    assert {s["source_version_id"] for s in slots} == {v1, v2}
    order = {
        r["version_id"]: r["order_key"]
        for r in repo.list_representation_versions("t1", asset_id, src)
    }
    assert current_slot(slots, v2, order)["source_version_id"] == v2
    assert current_slot(slots, v2, order)["stale"] is False
    only_old = [s for s in slots if s["source_version_id"] == v1]
    assert current_slot(only_old, v2, order)["stale"] is True

    produced = derivatives_by_source_version(
        src, repo.list_representations("t1", asset_id), {"rep-proxy": slots}
    )
    assert set(produced) == {v1, v2}


def test_an_overtaken_render_still_reports_the_current_version_id():
    repo = _repo(
        {
            "representation_id": "rep-proxy",
            "current_version_id": "ver-2",
            "content_hash": "serving-hash",
            "freshness": {"source_version_id": "sv-2"},
        }
    )
    repo.list_representation_versions.return_value = [
        {"version_id": "sv-2", "order_key": "2#"},
        {"version_id": "sv-1", "order_key": "1#"},
    ]
    result = _register(repo, _proxy_req("sv-1", "p1-late"))
    assert result["version_id"] == "ver-2"


def test_an_overtaken_render_leaves_the_live_locations_on_the_current_render(_real_table):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)
    asset_id, src, v1, v2 = _source_with_two_versions(repo)
    register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_proxy_for(src, v2, "p2"), user_id="u1"
    )
    register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_proxy_for(src, v1, "p1-late"), user_id="u1"
    )
    live = [
        r["uri"]
        for r in repo.get_representation_subtree("t1", asset_id, "rep-proxy")
        if r.get("entity_type") == "location"
    ]
    assert live == ["s3://d/proxy-p2.mp4"]


# ---------------------------------------------------------------------------
# A failed first registration leaves nothing behind, so a retry starts clean
# ---------------------------------------------------------------------------


def test_a_failed_first_registration_discards_the_representation_it_wrote():
    repo = _repo()
    repo.put_representation_version.side_effect = TypeError("Float types are not supported")

    with pytest.raises(TypeError, match="Float types"):
        register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")

    rep_id = repo.put_representation.call_args.args[2]["representation_id"]
    repo.delete_representation_rows.assert_called_once_with("t1", "a1", rep_id)


def test_a_failed_component_write_discards_the_new_representation():
    repo = _repo()
    repo.put_component.side_effect = RuntimeError("throttled")

    with pytest.raises(RuntimeError, match="throttled"):
        register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")

    rep_id = repo.put_representation.call_args.args[2]["representation_id"]
    repo.delete_representation_rows.assert_called_once_with("t1", "a1", rep_id)


def test_a_failure_before_any_write_deletes_nothing():
    repo = _repo()
    with pytest.raises(RoleError):
        register_representation(
            repo,
            tenant_id="t1",
            asset_id="a1",
            req=_rep_req(structure="multi_track_package", components=[_comp(kind="audio")]),
            user_id="u1",
        )
    repo.put_representation.assert_not_called()
    repo.delete_representation_rows.assert_not_called()


def test_a_failed_re_registration_never_deletes_the_existing_representation():
    repo = _repo(
        existing={
            "representation_id": "rep-proxy",
            "current_version_id": "ver-1",
            "content_hash": _representation_content_hash(_req().components),
        }
    )
    repo.put_component.side_effect = RuntimeError("throttled")
    req = _req().model_copy(update={"representation_id": "rep-proxy"})

    with pytest.raises(RuntimeError, match="throttled"):
        register_representation(repo, tenant_id="t1", asset_id="a1", req=req, user_id="u1")

    repo.delete_representation_rows.assert_not_called()


def test_a_failed_cleanup_still_raises_the_original_error():
    repo = _repo()
    repo.put_representation_version.side_effect = TypeError("Float types are not supported")
    repo.delete_representation_rows.side_effect = RuntimeError("cleanup failed")

    with pytest.raises(TypeError, match="Float types"):
        register_representation(repo, tenant_id="t1", asset_id="a1", req=_req(), user_id="u1")


def test_retries_after_a_failed_registration_leave_one_representation(_real_table, monkeypatch):
    """The defect end to end: each failed attempt minted a fresh id and left its row."""
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)
    ids = register_new_asset(repo, tenant_id="t1", req=_asset_req(), user_id="u1")
    asset_id = ids["asset_id"]

    real_put_version = repo.put_representation_version
    failures = {"left": 3}

    def flaky_put_version(*args, **kwargs):
        if failures["left"]:
            failures["left"] -= 1
            raise TypeError("Float types are not supported")
        return real_put_version(*args, **kwargs)

    monkeypatch.setattr(repo, "put_representation_version", flaky_put_version)

    for _ in range(3):
        with pytest.raises(TypeError):
            register_representation(
                repo, tenant_id="t1", asset_id=asset_id, req=_req(), user_id="u1"
            )
    result = register_representation(
        repo, tenant_id="t1", asset_id=asset_id, req=_req(), user_id="u1"
    )

    proxies = [
        rep
        for rep in repo.list_representations("t1", asset_id)
        if "proxy/editing" in rep.get("purposes", [])
    ]
    assert [rep["representation_id"] for rep in proxies] == [result["representation_id"]]
    tree = assemble_tree(repo.get_asset_tree("t1", asset_id))
    assert len(tree["representations"]) == 2
    proxy = next(r for r in tree["representations"] if "proxy/editing" in r["purposes"])
    assert len(proxy["components"]) == 1


def test_deleting_a_representations_rows_leaves_a_sibling_whose_id_extends_it(_real_table):
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None
    repo = AssetRepository(_TABLE)
    ids = register_new_asset(repo, tenant_id="t1", req=_asset_req(), user_id="u1")
    asset_id = ids["asset_id"]
    for rep_id in ("rep-1", "rep-10"):
        register_representation(
            repo,
            tenant_id="t1",
            asset_id=asset_id,
            req=_req().model_copy(update={"representation_id": rep_id}),
            user_id="u1",
        )

    assert repo.delete_representation_rows("t1", asset_id, "rep-1") > 0

    assert repo.get_representation("t1", asset_id, "rep-1") is None
    assert repo.get_representation_subtree("t1", asset_id, "rep-1") == []
    assert repo.list_representation_versions("t1", asset_id, "rep-1") == []
    assert repo.get_representation("t1", asset_id, "rep-10") is not None
    assert repo.get_representation_subtree("t1", asset_id, "rep-10")

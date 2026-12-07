from unittest.mock import MagicMock

import domain.resolve_service as svc_mod
import pytest
from domain.resolve_request import ResolveRequest
from domain.resolve_service import resolve
from domain.roles import RoleError


class _Ctx:
    tenant_id = "t1"
    user_id = "u1"
    is_admin = True


def _patch_presign(monkeypatch, url="https://signed.example/k.mp4"):
    monkeypatch.setattr(svc_mod, "generate_presigned_url", lambda bucket, key, expires_in=3600: url)


def _rep(rep_id="rep-p", purposes=("proxy/viewing",), structure="single_file", **extra):
    return {
        "representation_id": rep_id,
        "purposes": list(purposes),
        "current_version_id": "ver-1",
        "status": "active",
        "structure": structure,
        "technical": {},
        **extra,
    }


def _component(component_id, *, role, kind="video", fmt="mp4", **extra):
    return {
        "entity_type": "component",
        "component_id": component_id,
        "kind": kind,
        "format": fmt,
        "role": role,
        **extra,
    }


def _location(component_id, uri, status="available", **extra):
    return {
        "entity_type": "location",
        "location_id": f"loc-{component_id}",
        "component_id": component_id,
        "provider": "s3",
        "uri": uri,
        "storage_status": status,
        **extra,
    }


def _resolve(repo, accepts=("proxy/viewing",), **fields):
    return resolve(
        repo,
        tenant_id="t1",
        asset_id="a1",
        req=ResolveRequest.model_validate({"accepts": list(accepts), **fields}),
        ctx=_Ctx(),
    )


# ---------------------------------------------------------------------------
# The single-file happy path
# ---------------------------------------------------------------------------


def test_resolved_returns_a_component_list_and_a_signed_url(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mp4"),
    ]

    out = _resolve(repo)

    assert out["decision"] == "resolved"
    assert out["representation_id"] == "rep-p"
    # ALWAYS a list, length 1 for a single file, so no consumer branches on structure.
    assert out["component_count"] == 1
    assert [c["component_id"] for c in out["components"]] == ["comp-1"]
    assert out["primary_component_id"] == "comp-1"
    assert out["components"][0]["location"]["signed_url"] == "https://signed.example/k.mp4"


def test_resolved_carries_the_winning_copys_identity(monkeypatch):
    """version / content_hash / derived_from ride along so a caller can PIN what it
    read (presign-url@1.1.0 -> representation-register@1.2.0 derivedFrom)."""
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [
        _rep(
            current_version_id="ver-4",
            content_hash="crc64-v4",
            derived_from={"representation_id": "rep-src", "asset_id": "a1"},
        )
    ]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mp4"),
    ]

    out = _resolve(repo)

    assert out["version_id"] == "ver-4"
    assert out["content_hash"] == "crc64-v4"
    assert out["derived_from"] == {"representation_id": "rep-src", "asset_id": "a1"}


def test_identity_falls_back_to_the_intake_freshness_hash(monkeypatch):
    """A source/original row predating representation-level hashes still reports one."""
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [
        _rep(
            purposes=["source/original"],
            freshness={"source_content_hash": "crc64-intake"},
        )
    ]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mxf"),
    ]

    out = _resolve(repo, accepts=("source/original",))

    assert out["version_id"] == "ver-1"
    assert out["content_hash"] == "crc64-intake"
    assert out["derived_from"] is None


def test_identity_falls_back_to_the_single_components_hash(monkeypatch):
    """Connector intake stores the object's CRC64NVME on the COMPONENT row only, so
    a connector-ingested source/original resolved with content_hash None — and step
    reuse, anchored on it, never fired (found on a dev account)."""
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(purposes=["source/original"])]
    repo.get_representation_subtree.return_value = [
        _component(
            "comp-1", role="primary", content_hash="YqV7kSMe8rI=", checksum_algorithm="CRC64NVME"
        ),
        _location("comp-1", "s3://b/k.mp3"),
    ]

    out = _resolve(repo, accepts=("source/original",))

    assert out["content_hash"] == "YqV7kSMe8rI="


def test_a_multi_component_representation_has_no_single_hash(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [
        _rep(purposes=["source/original"], structure="multi_track_package")
    ]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="video", content_hash="h1"),
        _location("comp-1", "s3://b/v.mp4"),
        _component("comp-2", role="audio", content_hash="h2"),
        _location("comp-2", "s3://b/a.wav"),
    ]

    out = _resolve(repo, accepts=("source/original",), components="all")

    assert out["content_hash"] is None


def test_reports_the_purpose_that_matched_and_the_one_requested(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(purposes=["master/mezzanine"])]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mxf"),
    ]

    out = _resolve(repo, accepts=["proxy/viewing", "master/mezzanine"])

    # A caller must be able to see it got its second choice — that is what makes a
    # declared preference order different from a silent fallback.
    assert out["purpose"] == "master/mezzanine"
    assert out["purpose_requested"] == ["proxy/viewing", "master/mezzanine"]


def test_a_role_less_single_file_component_reads_as_primary(monkeypatch):
    # A single_file representation has exactly one legal slot, so this is a derivation
    # from the structure rather than a guess about intent.
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = [
        {"entity_type": "component", "component_id": "comp-1", "kind": "video", "format": "mp4"},
        _location("comp-1", "s3://b/k.mp4"),
    ]

    out = _resolve(repo)

    assert out["decision"] == "resolved"
    assert out["components"][0]["role"] == "primary"


def test_a_role_less_component_on_a_package_is_a_data_error(monkeypatch):
    # Every other structure has real choices, so a missing role cannot be derived and
    # must not be invented.
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = [
        {"entity_type": "component", "component_id": "comp-1", "kind": "audio"},
        _location("comp-1", "s3://b/a.wav"),
    ]

    with pytest.raises(RoleError, match="no role"):
        _resolve(repo)


# ---------------------------------------------------------------------------
# Refusals — each distinguishable, none substituted
# ---------------------------------------------------------------------------


def test_no_match_is_absent_and_never_reads_the_subtree(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(purposes=["master/preservation"])]

    out = _resolve(repo, accepts=["still/thumbnail"])

    assert out["decision"] == "no_match"
    assert out["reason"] == "absent"
    repo.get_representation_subtree.assert_not_called()


def test_denied_is_decided_before_any_location_is_read(monkeypatch):
    _patch_presign(monkeypatch)
    monkeypatch.setattr(
        svc_mod, "authorize_resolution", lambda ctx, rep, action="asset:resolve": False
    )
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]

    out = _resolve(repo)

    assert out["decision"] == "denied"
    repo.get_representation_subtree.assert_not_called()


@pytest.mark.parametrize("status", ["restore_initiated", "restore_expired"])
def test_cold_essence_is_archived_not_no_match(monkeypatch, status):
    # Distinct from no_match on purpose: the bytes exist and the fix is a restore, not
    # a re-ingest. A caller that cannot tell them apart cannot choose between waiting
    # and giving up.
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mxf", status=status),
    ]

    out = _resolve(repo)

    assert out["decision"] == "archived"
    assert out["archived_component_ids"] == ["comp-1"]


@pytest.mark.parametrize(
    "location_fields",
    [
        # A lifecycle rule moved the object; the Worker recorded the class, the status
        # stayed `available`. Before the fix this answered a signed URL whose GET failed.
        {"storage_class": "GLACIER"},
        {"storage_class": "DEEP_ARCHIVE"},
        {"storage_class": "INTELLIGENT_TIERING", "access_tier": "ARCHIVE_ACCESS"},
        {"storage_class": "INTELLIGENT_TIERING", "access_tier": "DEEP_ARCHIVE_ACCESS"},
        # A restored copy S3 has already dropped.
        {
            "storage_class": "GLACIER",
            "storage_status": "restore_completed",
            "restore_expiry": "2000-01-01T00:00:00Z",
        },
    ],
)
def test_an_offline_class_is_archived_whatever_the_status_says(monkeypatch, location_fields):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    fields = {"status": "available", **location_fields}
    status = fields.pop("status")
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mxf", status=status, **fields),
    ]

    out = _resolve(repo)

    assert out["decision"] == "archived"
    assert out["archived_component_ids"] == ["comp-1"]


@pytest.mark.parametrize(
    "location_fields",
    [
        {"storage_class": "GLACIER_IR"},
        {"storage_class": "STANDARD_IA"},
        {"storage_class": "INTELLIGENT_TIERING", "access_tier": "ARCHIVE_INSTANT_ACCESS"},
        {
            "storage_class": "DEEP_ARCHIVE",
            "storage_status": "restore_completed",
            "restore_expiry": "2999-01-01T00:00:00Z",
        },
    ],
)
def test_a_readable_class_resolves_and_names_its_storage_tier(monkeypatch, location_fields):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    fields = {"status": "available", **location_fields}
    status = fields.pop("status")
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mxf", status=status, **fields),
    ]

    out = _resolve(repo)

    assert out["decision"] == "resolved"
    assert out["components"][0]["location"]["storage_tier"] in ("nearline", "online", "offline")


def test_a_restored_location_is_usable(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mxf", status="restore_completed"),
    ]

    assert _resolve(repo)["decision"] == "resolved"


@pytest.mark.parametrize("status", ["deleted", "delete_marker"])
def test_deleted_essence_is_absent_not_archived(monkeypatch, status):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        _location("comp-1", "s3://b/k.mp4", status=status),
    ]

    out = _resolve(repo)

    assert out["decision"] == "no_match"
    assert out["reason"] == "absent"


def test_a_sibling_components_bytes_are_never_signed(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = [
        _component("comp-1", role="primary"),
        # The only location belongs to a DIFFERENT component.
        _location("comp-OTHER", "s3://b/other.mp4"),
    ]

    out = _resolve(repo)

    assert out["decision"] == "no_match"
    assert out["reason"] == "absent"
    assert out["unavailable_component_ids"] == ["comp-1"]


def test_a_representation_with_no_components_is_absent(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep()]
    repo.get_representation_subtree.return_value = []

    out = _resolve(repo)

    assert out["decision"] == "no_match"
    assert out["reason"] == "absent"


# ---------------------------------------------------------------------------
# Multi-component: primary vs all
# ---------------------------------------------------------------------------


def _package_subtree():
    return [
        # Deliberately NOT in role order — selection must not be positional.
        _component("comp-audio", role="audio.dialogue", kind="audio", fmt="wav"),
        _component("comp-manifest", role="manifest", kind="manifest", fmt="m3u8"),
        _component("comp-video", role="video", kind="video", fmt="mp4"),
        _location("comp-audio", "s3://b/a.wav"),
        _location("comp-manifest", "s3://b/index.m3u8"),
        _location("comp-video", "s3://b/v.mp4"),
    ]


def test_primary_mode_returns_the_manifest_not_the_first_row(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = _package_subtree()

    out = _resolve(repo)

    assert out["component_count"] == 1
    assert out["components"][0]["component_id"] == "comp-manifest"


def test_all_mode_returns_every_component(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = _package_subtree()

    out = _resolve(repo, components="all")

    assert out["component_count"] == 3
    assert {c["role"] for c in out["components"]} == {"manifest", "video", "audio.dialogue"}
    assert out["primary_component_id"] == "comp-manifest"


def test_a_package_with_no_manifest_is_ambiguous_under_primary(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = [
        _component("comp-audio", role="audio.dialogue", kind="audio"),
        _component("comp-video", role="video"),
        _location("comp-audio", "s3://b/a.wav"),
        _location("comp-video", "s3://b/v.mp4"),
    ]

    out = _resolve(repo)

    assert out["decision"] == "ambiguous"


def test_the_same_package_resolves_under_all(monkeypatch):
    # Ambiguity is only a problem when you must pick ONE. A caller asking for every
    # component has no choice to make — and refusing here is what previously forced
    # node authors back onto payload probing.
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = [
        _component("comp-audio", role="audio.dialogue", kind="audio"),
        _component("comp-video", role="video"),
        _location("comp-audio", "s3://b/a.wav"),
        _location("comp-video", "s3://b/v.mp4"),
    ]

    out = _resolve(repo, components="all")

    assert out["decision"] == "resolved"
    assert out["component_count"] == 2
    assert out["primary_component_id"] is None


def test_an_incomplete_package_is_refused_and_names_the_missing_component(monkeypatch):
    # Handing back six of seven tracks with no signal is the silent-degradation shape
    # this service exists to avoid.
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = [
        _component("comp-manifest", role="manifest", kind="manifest"),
        _component("comp-audio", role="audio.dialogue", kind="audio"),
        _location("comp-manifest", "s3://b/index.m3u8"),
        # comp-audio has no location at all.
    ]

    out = _resolve(repo, components="all")

    assert out["decision"] == "no_match"
    assert out["unavailable_component_ids"] == ["comp-audio"]


def test_one_cold_track_archives_the_whole_package(monkeypatch):
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = [
        _component("comp-manifest", role="manifest", kind="manifest"),
        _component("comp-audio", role="audio.dialogue", kind="audio"),
        _location("comp-manifest", "s3://b/index.m3u8"),
        _location("comp-audio", "s3://b/a.wav", status="restore_initiated"),
    ]

    out = _resolve(repo, components="all")

    assert out["decision"] == "archived"
    assert out["archived_component_ids"] == ["comp-audio"]


# ---------------------------------------------------------------------------
# Lazy signing
# ---------------------------------------------------------------------------


def test_sign_false_returns_the_uri_and_mints_nothing(monkeypatch):
    # An inventory caller should not pay to mint URLs it will not use, nor hold URLs
    # whose expiry it does not control.
    minted = []

    def _explode(bucket, key, expires_in=3600):
        minted.append((bucket, key))
        return "https://should-not-be-called/"

    monkeypatch.setattr(svc_mod, "generate_presigned_url", _explode)
    repo = MagicMock()
    repo.list_representations.return_value = [_rep(structure="multi_track_package")]
    repo.get_representation_subtree.return_value = _package_subtree()

    out = _resolve(repo, components="all", sign=False)

    assert out["decision"] == "resolved"
    assert minted == []
    for component in out["components"]:
        assert component["location"]["uri"]
        assert "signed_url" not in component["location"]


# ---------------------------------------------------------------------------
# Frame sequences — the index track is the entry point, and there is no
# positional fallback any more
# ---------------------------------------------------------------------------


def _filmstrip_rep():
    return _rep(rep_id="rep-scrub", purposes=["still/filmstrip"], structure="frame_sequence")


def test_a_filmstrip_resolves_its_index_track_not_its_frames(monkeypatch):
    _patch_presign(monkeypatch, url="https://signed.example/index.vtt")
    repo = MagicMock()
    repo.list_representations.return_value = [_filmstrip_rep()]
    repo.get_representation_subtree.return_value = [
        # Frames row FIRST — selection must not be positional.
        _component("comp-frames", role="frames", kind="image", fmt="jpg"),
        _component("comp-index", role="index", kind="webvtt", fmt="vtt"),
        _location("comp-frames", "s3://b/frames/"),
        _location("comp-index", "s3://b/index.vtt"),
    ]

    out = _resolve(repo, accepts=["still/filmstrip"])

    assert out["decision"] == "resolved"
    assert out["components"][0]["component_id"] == "comp-index"


def test_a_filmstrip_with_no_index_is_ambiguous_rather_than_handing_back_a_frame(monkeypatch):
    # This replaces a "falls back to the first component" behaviour. Returning the raw
    # frame sequence to a caller that asked for one component means handing back one
    # image out of forty thousand and calling it the answer.
    _patch_presign(monkeypatch)
    repo = MagicMock()
    repo.list_representations.return_value = [_filmstrip_rep()]
    repo.get_representation_subtree.return_value = [
        _component("comp-frames", role="frames", kind="image", fmt="jpg"),
        _location("comp-frames", "s3://b/frames/"),
    ]

    out = _resolve(repo, accepts=["still/filmstrip"])

    assert out["decision"] == "ambiguous"


class TestExactGenerationResolution:
    def test_current_generation_is_selected_by_id_and_version(self, monkeypatch):
        _patch_presign(monkeypatch)
        repo = MagicMock()
        repo.get_representation.return_value = _rep(
            rep_id="rep-transcript", purposes=("text/transcript",), current_version_id="ver-4"
        )
        repo.get_representation_subtree.return_value = [
            _component("comp-1", role="primary", kind="text", fmt="json"),
            _location("comp-1", "s3://derived/transcript-v4.json"),
        ]

        out = _resolve(
            repo,
            accepts=("text/transcript",),
            constraints={"representationId": "rep-transcript", "representationVersionId": "ver-4"},
        )

        assert out["decision"] == "resolved"
        assert out["representation_id"] == "rep-transcript"
        assert out["version_id"] == "ver-4"
        assert out["components"][0]["location"]["uri"].endswith("transcript-v4.json")
        repo.list_representations.assert_not_called()

    def test_superseded_generation_uses_immutable_snapshot_locations(self, monkeypatch):
        _patch_presign(monkeypatch)
        repo = MagicMock()
        repo.get_representation.return_value = _rep(
            rep_id="rep-transcript", purposes=("text/transcript",), current_version_id="ver-5"
        )
        repo.get_representation_version.return_value = {
            "representation_id": "rep-transcript",
            "purposes": ["text/transcript"],
            "version_id": "ver-4",
            "status": "active",
            "structure": "single_file",
            "technical": {"mediaType": "text"},
            "content_hash": "sha-v4",
            "components": [
                {
                    "component_id": "comp-1",
                    "role": "primary",
                    "kind": "text",
                    "format": "json",
                }
            ],
            "component_locations": [
                {
                    "component_id": "comp-1",
                    "provider": "s3",
                    "uri": "s3://derived/transcript-v4.json",
                    "storage_status": "available",
                    "origin": "managed",
                }
            ],
        }
        repo.get_representation_subtree.return_value = [
            _component("comp-1", role="primary", kind="text", fmt="json"),
            _location("comp-1", "s3://derived/transcript-v5.json"),
        ]

        out = _resolve(
            repo,
            accepts=("text/transcript",),
            constraints={"representationId": "rep-transcript", "representationVersionId": "ver-4"},
        )

        assert out["version_id"] == "ver-4"
        assert out["content_hash"] == "sha-v4"
        assert out["components"][0]["location"]["uri"].endswith("transcript-v4.json")

    def test_missing_pinned_generation_never_falls_back_to_current(self, monkeypatch):
        _patch_presign(monkeypatch)
        repo = MagicMock()
        repo.get_representation.return_value = _rep(
            rep_id="rep-transcript", purposes=("text/transcript",), current_version_id="ver-5"
        )
        repo.get_representation_version.return_value = None

        out = _resolve(
            repo,
            accepts=("text/transcript",),
            constraints={"representationId": "rep-transcript", "representationVersionId": "ver-4"},
        )

        assert out["decision"] == "no_match"
        repo.get_representation_subtree.assert_not_called()

# ruff: noqa: F811 — the moto harness fixtures are imported from test_overwrite_versioning
"""Link-as-version copies the source file's raw tags and named values to the target."""

from __future__ import annotations

from domain.link_service import link_as_version

from tests.assets.api.routes.test_overwrite_versioning import (  # noqa: F401
    OTHER,
    URI,
    _register_at,
    repo,
)


def _meta(standard: str) -> dict:
    return {"standard": standard, "version": 1, "field_count": 1, "parts": 1}


def _tag_rows(repo, asset_id, rep_id, version_id) -> None:
    repo.replace_embedded_block(
        "t1",
        asset_id,
        rep_id,
        version_id,
        _meta("mediainfo"),
        [
            {
                "standard": "mediainfo",
                "version": 1,
                "part": 0,
                "fields": [{"path": "a", "value": "1"}],
            }
        ],
        named={"technical.video": {"width": 1920}},
        block_versions={"technical.video": "1.0.0"},
    )


def test_the_targets_new_version_reads_the_copied_rows_and_the_source_is_gone(repo):
    target = _register_at(URI, checksum="t-1")
    standalone = _register_at(OTHER, checksum="o-1", size=7, at=2)
    source_rep = repo.get_representation(
        "t1", standalone["assetId"], standalone["representationId"]
    )
    _tag_rows(
        repo,
        standalone["assetId"],
        standalone["representationId"],
        source_rep["current_version_id"],
    )

    result = link_as_version(
        repo,
        tenant_id="t1",
        source_asset_id=standalone["assetId"],
        target_asset_id=target["assetId"],
        target_rep_id=target["representationId"],
        user_id="u",
    )

    new_version = result["to_version_id"]
    assert new_version != target["versionId"]
    block = repo.get_embedded_block(
        "t1", target["assetId"], target["representationId"], new_version, "mediainfo"
    )
    assert block["fields"] == [{"path": "a", "value": "1"}]
    assert block["named"]["technical.video"]["width"] == 1920
    assert block["block_versions"] == {"technical.video": "1.0.0"}
    # The source asset's rows died with it.
    assert repo.find_meta_core("t1", standalone["assetId"]) is None
    assert (
        repo.list_embedded_block_metas(
            "t1",
            standalone["assetId"],
            standalone["representationId"],
            source_rep["current_version_id"],
        )
        == []
    )


def test_the_target_keeps_its_pointer_and_its_old_versions_rows(repo):
    target = _register_at(URI, checksum="t-1")
    standalone = _register_at(OTHER, checksum="o-1", size=7, at=2)
    _tag_rows(repo, target["assetId"], target["representationId"], target["versionId"])

    link_as_version(
        repo,
        tenant_id="t1",
        source_asset_id=standalone["assetId"],
        target_asset_id=target["assetId"],
        target_rep_id=target["representationId"],
        user_id="u",
    )

    core = repo.find_meta_core("t1", target["assetId"])
    assert core["source_representation_id"] == target["representationId"]
    old = repo.get_embedded_block(
        "t1", target["assetId"], target["representationId"], target["versionId"], "mediainfo"
    )
    assert old is not None


def test_a_source_without_tag_rows_links_as_before(repo):
    target = _register_at(URI, checksum="t-1")
    standalone = _register_at(OTHER, checksum="o-1", size=7, at=2)

    result = link_as_version(
        repo,
        tenant_id="t1",
        source_asset_id=standalone["assetId"],
        target_asset_id=target["assetId"],
        target_rep_id=target["representationId"],
        user_id="u",
    )

    assert (
        repo.list_embedded_block_metas(
            "t1", target["assetId"], target["representationId"], result["to_version_id"]
        )
        == []
    )

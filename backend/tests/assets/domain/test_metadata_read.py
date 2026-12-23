"""The asset's global metadata: the source file's named values, read as a view."""

import boto3
import pytest
from domain.global_metadata import read_representation_metadata, source_file_overlay
from domain.metadata_service import resolve_metadata_read
from moto import mock_aws

from tests.assets.infra.test_repository_embedded import _create_table

TABLE = "test-assets-table"
T, A, REP, VER = "t1", "a1", "rep-src", "v3"


@pytest.fixture
def repo():
    with mock_aws():
        _create_table(boto3.resource("dynamodb", region_name="us-east-1"))
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


def _asset(repo, *, pointer=REP, metadata=None):
    core = {"asset_id": A, "title": "T", "metadata": metadata or {}}
    if pointer:
        core["source_representation_id"] = pointer
    repo.put_meta_core(T, A, core)
    repo.put_representation(
        T,
        A,
        {"representation_id": REP, "purposes": ["source/original"], "current_version_id": VER},
    )
    repo.put_representation(
        T,
        A,
        {"representation_id": "rep-proxy", "purposes": ["proxy"], "current_version_id": "p1"},
    )


def _tags(repo, standard, named, versions, *, rep=REP, ver=VER, count=3):
    repo.replace_embedded_block(
        T,
        A,
        rep,
        ver,
        {"standard": standard, "version": 1, "field_count": count, "parts": 1},
        [{"standard": standard, "version": 1, "part": 0, "fields": [{"path": "x", "value": "1"}]}],
        named=named,
        block_versions=versions,
    )


def test_the_source_files_values_come_back_as_marked_namespaces(repo):
    _asset(repo)
    _tags(
        repo,
        "mediainfo",
        {
            "technical.video": {"width": 1920, "frameRate": 29.97},
            "technical.general": {"duration": 12},
        },
        {"technical.video": "1.2.0", "technical.general": "1.0.0"},
    )

    read = resolve_metadata_read(repo, tenant_id=T, asset_id=A)

    assert read["metadata"]["technical.video"] == {"width": 1920, "frameRate": 29.97}
    assert isinstance(read["metadata"]["technical.video"]["width"], int)
    by_ns = {n["namespace"]: n for n in read["namespaces"]}
    video = by_ns["technical.video"]
    assert video["read_only"] is True and video["versioned"] is False
    assert video["active_version"] is None and video["version_count"] == 0
    assert video["compliance_status"] == "unvalidated"
    assert video["block_version"] == "1.2.0"
    assert video["source"] == {"representation_id": REP, "version_id": VER}
    assert [n["namespace"] for n in read["namespaces"]] == sorted(by_ns)


def test_the_global_namespace_replaces_a_mirror_value_of_the_same_name(repo):
    _asset(repo, metadata={"technical.video": {"width": 1}, "descriptive.base": {"tags": ["a"]}})
    _tags(repo, "mediainfo", {"technical.video": {"width": 1920}}, {"technical.video": "1.0.0"})

    read = resolve_metadata_read(repo, tenant_id=T, asset_id=A)

    assert read["metadata"]["technical.video"] == {"width": 1920}
    assert read["metadata"]["descriptive.base"] == {"tags": ["a"]}
    names = [n["namespace"] for n in read["namespaces"]]
    assert names.count("technical.video") == 1


def test_an_asset_without_a_pointer_reads_no_global_namespaces(repo):
    _asset(repo, pointer=None)
    _tags(repo, "mediainfo", {"technical.video": {"width": 1920}}, {"technical.video": "1.0.0"})

    read = resolve_metadata_read(repo, tenant_id=T, asset_id=A)

    assert "technical.video" not in read["metadata"]
    assert read["namespaces"] == []


def test_a_pointer_to_a_missing_file_or_a_file_without_tags_reads_nothing(repo):
    _asset(repo, pointer="rep-gone")
    assert source_file_overlay(
        repo, tenant_id=T, asset_id=A, core={"source_representation_id": "rep-gone"}
    ) == ({}, [])
    assert source_file_overlay(
        repo, tenant_id=T, asset_id=A, core={"source_representation_id": REP}
    ) == ({}, [])


def test_only_the_source_files_current_version_counts(repo):
    _asset(repo)
    _tags(
        repo,
        "mediainfo",
        {"technical.video": {"width": 640}},
        {"technical.video": "1.0.0"},
        ver="v2",
    )
    _tags(repo, "mediainfo", {"technical.video": {"width": 1920}}, {"technical.video": "1.0.0"})
    _tags(
        repo,
        "mediainfo",
        {"technical.video": {"width": 99}},
        {"technical.video": "1.0.0"},
        rep="rep-proxy",
        ver="p1",
    )

    read = resolve_metadata_read(repo, tenant_id=T, asset_id=A)

    assert read["metadata"]["technical.video"] == {"width": 1920}


def test_two_standards_that_fill_one_namespace_merge(repo):
    _asset(repo)
    _tags(repo, "exif", {"embedded.exif": {"make": "Canon"}}, {"embedded.exif": "1.0.0"})
    _tags(repo, "xmp", {"embedded.exif": {"model": "R5"}}, {"embedded.exif": "1.0.0"})

    read = resolve_metadata_read(repo, tenant_id=T, asset_id=A)

    assert read["metadata"]["embedded.exif"] == {"make": "Canon", "model": "R5"}


# -- one file ----------------------------------------------------------------------------------


def test_one_files_namespaces_and_tag_counts(repo):
    _asset(repo)
    _tags(
        repo,
        "mediainfo",
        {"technical.video": {"width": 1920}},
        {"technical.video": "1.2.0"},
        count=212,
    )
    _tags(repo, "exif", {}, {}, count=9)

    out = read_representation_metadata(repo, tenant_id=T, asset_id=A, rep_id=REP)

    assert out["asset_id"] == A and out["representation_id"] == REP and out["version_id"] == VER
    assert out["is_source_file"] is True
    assert out["namespaces"] == [
        {
            "namespace": "technical.video",
            "standard": "mediainfo",
            "block_version": "1.2.0",
            "read_only": True,
            "value": {"width": 1920},
        }
    ]
    assert out["tags"] == [
        {"standard": "exif", "field_count": 9},
        {"standard": "mediainfo", "field_count": 212},
    ]


def test_another_file_is_not_the_source_file_and_may_have_no_values(repo):
    _asset(repo)

    out = read_representation_metadata(repo, tenant_id=T, asset_id=A, rep_id="rep-proxy")

    assert out["is_source_file"] is False
    assert out["namespaces"] == [] and out["tags"] == []


def test_a_historical_version_is_read_by_id(repo):
    _asset(repo)
    _tags(
        repo,
        "mediainfo",
        {"technical.video": {"width": 640}},
        {"technical.video": "1.0.0"},
        ver="v2",
    )

    out = read_representation_metadata(repo, tenant_id=T, asset_id=A, rep_id=REP, version_id="v2")

    assert out["version_id"] == "v2"
    assert out["namespaces"][0]["value"] == {"width": 640}


def test_an_unknown_asset_or_file_is_none(repo):
    _asset(repo)

    assert read_representation_metadata(repo, tenant_id=T, asset_id="ghost", rep_id=REP) is None
    assert read_representation_metadata(repo, tenant_id=T, asset_id=A, rep_id="rep-ghost") is None


def test_another_tenants_asset_is_unknown(repo):
    _asset(repo)

    assert read_representation_metadata(repo, tenant_id="t2", asset_id=A, rep_id=REP) is None

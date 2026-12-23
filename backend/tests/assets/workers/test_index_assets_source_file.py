"""The asset document carries the source file's named values and no other file's."""

from __future__ import annotations

from workers.index_assets.logic import build_namespace_metadata


class _Repo:
    """list_meta_aliases + the file reads the overlay makes."""

    def __init__(self, files: dict[tuple[str, str], list[dict]], current: dict[str, str]):
        self.files = files  # (rep_id, version_id) -> META rows
        self.current = current  # rep_id -> current version id
        self.reads: list[tuple[str, str]] = []

    def list_meta_aliases(self, tenant_id, asset_id):  # noqa: ARG002
        return []

    def get_representation(self, tenant_id, asset_id, rep_id):  # noqa: ARG002
        version = self.current.get(rep_id)
        return {"representation_id": rep_id, "current_version_id": version} if version else None

    def list_embedded_block_metas(self, tenant_id, asset_id, rep_id, version_id):  # noqa: ARG002
        self.reads.append((rep_id, version_id))
        return list(self.files.get((rep_id, version_id), []))


_VIDEO = {
    "standard": "mediainfo",
    "named": {"technical.video": {"width": 1920, "height": 1080}},
    "block_versions": {"technical.video": "1.0.0"},
}


def test_the_source_files_named_values_are_indexed_under_their_namespace():
    repo = _Repo({("rep-1", "v2"): [_VIDEO]}, {"rep-1": "v2"})

    metadata = build_namespace_metadata(repo, "t1", "a1", source_representation_id="rep-1")

    assert metadata == {"technical.video": {"width": 1920, "height": 1080}}


def test_another_files_values_are_never_read():
    repo = _Repo(
        {("rep-1", "v2"): [_VIDEO], ("rep-proxy", "p1"): [_VIDEO]},
        {"rep-1": "v2", "rep-proxy": "p1"},
    )

    build_namespace_metadata(repo, "t1", "a1", source_representation_id="rep-1")

    assert repo.reads == [("rep-1", "v2")]


def test_no_pointer_means_no_global_values_and_no_read():
    repo = _Repo({("rep-1", "v2"): [_VIDEO]}, {"rep-1": "v2"})

    assert build_namespace_metadata(repo, "t1", "a1") == {}
    assert build_namespace_metadata(repo, "t1", "a1", source_representation_id=None) == {}
    assert repo.reads == []


def test_only_the_current_version_counts():
    repo = _Repo(
        {("rep-1", "v1"): [{**_VIDEO, "named": {"technical.video": {"width": 640}}}]},
        {"rep-1": "v2"},
    )

    assert build_namespace_metadata(repo, "t1", "a1", source_representation_id="rep-1") == {}


def test_a_missing_source_file_is_not_fatal():
    repo = _Repo({}, {})

    assert build_namespace_metadata(repo, "t1", "a1", source_representation_id="rep-gone") == {}


def test_a_failing_file_read_never_fails_indexing_and_keeps_the_rest():
    class _Broken(_Repo):
        def list_embedded_block_metas(self, *a, **k):
            raise RuntimeError("dynamo down")

    repo = _Broken({}, {"rep-1": "v2"})

    assert build_namespace_metadata(repo, "t1", "a1", source_representation_id="rep-1") == {}


def test_the_overlay_sits_beside_the_asset_namespaces_and_the_mirror():
    repo = _Repo({("rep-1", "v2"): [_VIDEO]}, {"rep-1": "v2"})

    metadata = build_namespace_metadata(
        repo,
        "t1",
        "a1",
        mirror={"descriptive.base": {"tags": ["a"]}},
        source_representation_id="rep-1",
    )

    assert set(metadata) == {"descriptive.base", "technical.video"}


def test_the_file_wins_over_a_mirror_value_of_the_same_namespace():
    repo = _Repo({("rep-1", "v2"): [_VIDEO]}, {"rep-1": "v2"})

    metadata = build_namespace_metadata(
        repo,
        "t1",
        "a1",
        mirror={"technical.video": {"width": 1}},
        source_representation_id="rep-1",
    )

    assert metadata["technical.video"]["width"] == 1920

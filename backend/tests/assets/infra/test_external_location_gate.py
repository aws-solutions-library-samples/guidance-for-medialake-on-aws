"""The Original location gate: no byte reader ever sees an ``origin: external`` location.

An asset copied from another system holds two locations on its source component: the S3
copy Media Lake reads, and the Original (a record of where the file came from). This
suite builds such an asset in a moto table and exercises every repository path that
reads location rows, then scans the assets code for anything that could reach the
Original's rows another way. A failure here means a byte reader (resolve, downloads,
tiering, version snapshots, pruning, deletion reconcile, purge) could be handed a
``gs://`` or ``https://…blob…`` address as if it were bytes.
"""

from __future__ import annotations

import ast
import pathlib
import re

import boto3
import pytest
from domain.original_location import ORIGIN_EXTERNAL, is_external, original_row
from domain.storage_roots import Locator, StorageRoot, source_root_id
from infra import keys
from moto import mock_aws

from tests.assets.infra.test_repository_v2 import TABLE, _create_table

T, A, REP, COMP = "t1", "a1", "rep-src", "comp-main"
COPY_URI = "s3://ml-dev-connector-c1-xabc1234/raw/clip.mxf"
ASSETS_SRC = pathlib.Path(__file__).resolve().parents[3] / "src" / "assets"


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(ddb)
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)
        _repo_mod._dynamodb = None


def _source_root() -> StorageRoot:
    return StorageRoot(
        root_id=source_root_id("c-1"),
        tenant_id=T,
        locator=Locator(provider="gcs", bucket="acme-raw", region=""),
        config_rev=1,
    )


def _original(**location) -> dict:
    return original_row(
        _source_root(),
        representation_id=REP,
        component_id=COMP,
        location={"key": "raw/clip.mxf", "state": "available", **location},
        removed_at_source=False,
        now_iso="2026-12-19T00:00:00Z",
    )


@pytest.fixture
def asset(repo):
    """An asset with one S3 copy and its Original on the same component."""
    repo.put_meta_core(
        T,
        A,
        {
            "asset_id": A,
            "status": "active",
            "connector_id": "c-1",
            "source_facts": {"connector_id": "c-1", "file_id": "f", "system": "gcs"},
        },
    )
    repo.put_representation(
        T,
        A,
        {"representation_id": REP, "asset_id": A, "purposes": ["source/original"]},
    )
    repo.put_component(T, A, REP, {"component_id": COMP})
    repo.put_location(
        T,
        A,
        REP,
        COMP,
        {
            "location_id": "loc-copy",
            "component_id": COMP,
            "root_id": "c-1",
            "provider": "s3",
            "key": "raw/clip.mxf",
            "uri": COPY_URI,
            "origin": "connector",
            "storage_status": "available",
        },
    )
    repo.put_source_facts(
        T,
        A,
        {"connector_id": "c-1", "file_id": "f", "system": "gcs"},
        expected_revision=None,
        original=_original(),
    )
    return repo


def _assert_no_external(rows):
    leaked = [r for r in rows if is_external(r) or str(r.get("uri", "")).startswith("gs://")]
    assert leaked == [], f"a byte reader saw the Original: {leaked}"


class TestRepositoryReaders:
    def test_the_original_is_stored_outside_the_rep_range(self, asset):
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        item = table.get_item(
            Key={
                "PK": keys.asset_pk(T, A),
                "SK": keys.sk_external_location(REP, COMP, _original()["location_id"]),
            }
        )["Item"]
        assert item["origin"] == ORIGIN_EXTERNAL and item["uri"] == "gs://acme-raw/raw/clip.mxf"
        assert not item["SK"].startswith("REP#")

    def test_list_locations_leaves_it_out_unless_asked(self, asset):
        default = asset.list_locations(T, A)
        assert [loc["uri"] for loc in default] == [COPY_URI]
        both = asset.list_locations(T, A, include_external=True)
        assert sorted(loc["uri"] for loc in both) == sorted(
            [COPY_URI, "gs://acme-raw/raw/clip.mxf"]
        )

    def test_find_location_in_asset_cannot_find_it(self, asset):
        assert asset.find_location_in_asset(T, A, _original()["location_id"]) is None
        assert asset.find_location_in_asset(T, A, "loc-copy")["uri"] == COPY_URI

    def test_the_asset_tree_leaves_it_out_unless_asked(self, asset):
        _assert_no_external(asset.get_asset_tree(T, A))
        rows = asset.get_asset_tree(T, A, include_external=True)
        assert sum(1 for r in rows if is_external(r)) == 1

    @pytest.mark.parametrize(
        "reader",
        [
            lambda r: r.get_representation_subtree(T, A, REP),
            lambda r: r.get_components(T, A, REP),
            lambda r: r.list_rep_rows(T, A),
        ],
        ids=["representation_subtree", "components", "rep_rows"],
    )
    def test_rep_range_readers_never_see_it(self, asset, reader):
        _assert_no_external(reader(asset))

    def test_uris_named_on_the_asset_do_not_include_it(self, asset):
        assert asset.uris_named_on_asset(T, A) == {COPY_URI}

    def test_pruning_the_component_keeps_the_original(self, asset):
        assert asset.prune_component_locations(T, A, REP, COMP, ["loc-copy"]) == 0
        assert len(asset.list_locations(T, A, include_external=True)) == 2

    def test_no_location_pointer_is_written_for_it(self, asset):
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        pointers = [i for i in table.scan()["Items"] if "#LOCPTR#" in i["PK"]]
        assert pointers == []
        assert asset.find_locptr(T, "gcs", "gs://acme-raw/raw/clip.mxf") is None

    def test_put_location_refuses_an_external_row(self, asset):
        with pytest.raises(ValueError):
            asset.put_location(T, A, REP, COMP, _original())

    def test_the_purge_records_no_pointer_or_file_for_it(self, asset):
        from workers.trash_purge.handler import _recorded_locations

        found = _recorded_locations(asset.read_asset_partition(T, A))
        assert found == {("s3", COPY_URI)}

    def test_deleting_the_component_deletes_its_original(self, asset):
        asset.delete_component(T, A, REP, COMP)
        assert asset.list_locations(T, A, include_external=True) == []

    def test_a_purge_deletes_its_row(self, asset):
        asset.permanently_delete(T, A)
        assert asset.list_locations(T, A, include_external=True) == []


# --- static scan -----------------------------------------------------------------------

#: The only modules that may name the Original's sort-key family.
_KEY_OWNERS = {"infra/keys.py", "infra/repositories.py"}
#: The only modules that may ask a repository read for Originals.
_EXTERNAL_READERS = {"api/routes/get_asset.py", "domain/source_facts_service.py"}


def _code(text: str) -> str:
    """The module's code without comments and docstrings."""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body[0] = ast.Pass()
    return ast.unparse(tree)


def _sources():
    for path in ASSETS_SRC.rglob("*.py"):
        yield path.relative_to(ASSETS_SRC).as_posix(), _code(path.read_text(encoding="utf-8"))


def test_only_the_repository_names_the_original_key_family():
    pattern = re.compile(r"EXTLOC#|SK_EXTERNAL_LOCATION_PREFIX|sk_external_location")
    offenders = {name for name, text in _sources() if pattern.search(text)} - _KEY_OWNERS
    assert offenders == set()


def test_only_the_asset_read_and_the_source_facts_service_include_originals():
    pattern = re.compile(r"include_external\s*=\s*True")
    offenders = {name for name, text in _sources() if pattern.search(text)} - _EXTERNAL_READERS
    assert offenders == set()


def test_the_scan_sees_the_code_it_guards():
    """The scans above would pass vacuously if they read nothing."""
    sources = dict(_sources())
    assert "SK_EXTERNAL_LOCATION_PREFIX" in sources["infra/repositories.py"]
    assert "include_external" in sources["infra/repositories.py"]

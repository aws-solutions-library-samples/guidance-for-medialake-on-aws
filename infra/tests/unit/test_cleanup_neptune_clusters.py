"""The cleanup sweep must only ever delete Neptune clusters.

Neptune shares the ``rds`` ARN namespace with RDS and Aurora, so the tag lookup the
sweep uses returns any tagged ``rds`` cluster. These tests execute
``list_neptune_clusters`` from cicd/medialake-cleanup.yaml against stub clients and
pin that only clusters the Neptune-engine listing confirms are returned.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


class _Neptune:
    def __init__(self, clusters, *, fail=False):
        self._clusters = clusters
        self._fail = fail

    def get_paginator(self, _name):
        outer = self

        class _P:
            def paginate(self, **kwargs):
                if outer._fail:
                    raise RuntimeError("AccessDenied")
                assert kwargs["Filters"] == [{"Name": "engine", "Values": ["neptune"]}]
                yield {"DBClusters": outer._clusters}

        return _P()


def _namespace(neptune: _Neptune, tagged: set[str]) -> dict:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = doc["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: neptune
    fake.session = types.SimpleNamespace(
        Session=lambda: types.SimpleNamespace(region_name="us-east-1")
    )
    saved = sys.modules.get("boto3")
    sys.modules["boto3"] = fake
    ns: dict = {}
    try:
        exec(compile(code, "cleanup", "exec"), ns)  # noqa: S102
    finally:
        if saved is not None:
            sys.modules["boto3"] = saved
        else:
            sys.modules.pop("boto3", None)
    ns["get_tagged_names"] = lambda prefix, service: set(tagged) if service == "rds" else set()
    ns["_neptune_client"] = lambda: neptune
    return ns


def _list(ns: dict) -> set[str]:
    return ns["list_neptune_clusters"]("m2-dev")


def test_prefix_matched_neptune_clusters_are_listed():
    ns = _namespace(
        _Neptune([{"DBClusterIdentifier": "m2-dev-neptune", "Engine": "neptune"}]), set()
    )
    assert _list(ns) == {"m2-dev-neptune"}


def test_a_tagged_aurora_cluster_is_never_listed():
    neptune = _Neptune([{"DBClusterIdentifier": "m2-dev-neptune", "Engine": "neptune"}])
    ns = _namespace(neptune, {"m2-dev-neptune", "some-aurora-db"})
    assert _list(ns) == {"m2-dev-neptune"}


def test_a_tagged_neptune_cluster_without_the_prefix_is_listed():
    neptune = _Neptune([{"DBClusterIdentifier": "renamed-graph", "Engine": "neptune"}])
    ns = _namespace(neptune, {"renamed-graph"})
    assert _list(ns) == {"renamed-graph"}


def test_a_failed_listing_returns_nothing_rather_than_unconfirmed_tags():
    ns = _namespace(_Neptune([], fail=True), {"m2-dev-neptune", "some-aurora-db"})
    assert _list(ns) == set()


def test_another_prefix_is_not_listed():
    neptune = _Neptune([{"DBClusterIdentifier": "m2-prod-neptune", "Engine": "neptune"}])
    assert _list(_namespace(neptune, set())) == set()

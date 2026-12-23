"""The cleanup sweep pages Athena by NextToken and never deletes a KeepBuckets bucket.

``list_work_groups`` and ``list_prepared_statements`` have no boto3 paginator. The sweep
called ``get_paginator`` on them, which raised, so Athena workgroups were never swept.
The sweep also deleted the operator's own deploy source bucket when its name started
with the prefix; the stack's ``KeepBuckets`` parameter now protects such buckets.
These tests run the real functions from cicd/medialake-cleanup.yaml against stubs.
"""

from __future__ import annotations

import re
import sys
import types
from pathlib import Path

import boto3
import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _doc() -> dict:
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)


def _sweep_namespace(client) -> dict:
    code = _doc()["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: client
    fake.resource = lambda *a, **k: client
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
    ns["get_tagged_names"] = lambda prefix, svc: set()
    ns["make_client"] = lambda svc: client
    ns["make_resource"] = lambda svc: client
    return ns


class _Athena:
    """Stub Athena: list calls return one page per call with NextToken; no paginators."""

    def __init__(self, workgroups: list[str], statements: list[str]) -> None:
        self.workgroups, self.statements = workgroups, statements
        self.deleted_wg: list[str] = []
        self.deleted_ps: list[str] = []

    def get_paginator(self, name):
        if name in ("list_work_groups", "list_prepared_statements"):
            raise AssertionError(f"Operation cannot be paginated: {name}")
        return types.SimpleNamespace(paginate=lambda **kw: iter([{}]))

    @staticmethod
    def _page(items, key, token, build):
        start = int(token or 0)
        page = {key: [build(i) for i in items[start : start + 2]]}
        if start + 2 < len(items):
            page["NextToken"] = str(start + 2)
        return page

    def list_work_groups(self, NextToken=None):
        return self._page(self.workgroups, "WorkGroups", NextToken, lambda n: {"Name": n})

    def list_prepared_statements(self, WorkGroup, NextToken=None):
        return self._page(
            self.statements, "PreparedStatements", NextToken, lambda n: {"StatementName": n}
        )

    def delete_prepared_statement(self, StatementName, WorkGroup):
        self.deleted_ps.append(f"{WorkGroup}/{StatementName}")

    def delete_work_group(self, WorkGroup, RecursiveDeleteOption=True):
        self.deleted_wg.append(WorkGroup)

    def __getattr__(self, name):
        if name.startswith("delete_"):
            return lambda **kw: None
        if name.startswith(("list_", "get_", "stop_", "batch_")):
            return lambda **kw: {}
        raise AttributeError(name)


def test_athena_workgroups_on_every_page_are_swept():
    names = ["primary", "ml2-dev-a", "ml2-dev-b", "other-x", "ml2-dev-c"]
    athena = _Athena(names, ["s1", "s2", "s3"])
    ns = _sweep_namespace(athena)
    cleaned, errors = ns["cleanup_athena"]("ml2")
    assert not [e for e in errors if "athena-workgroups-list" in e], errors
    assert sorted(athena.deleted_wg) == ["ml2-dev-a", "ml2-dev-b", "ml2-dev-c"]
    # Prepared statements on the second page are deleted too.
    assert "ml2-dev-a/s3" in athena.deleted_ps


class _Bucket:
    def __init__(self, store, name):
        self.store, self.name = store, name
        empty = types.SimpleNamespace(delete=lambda: None)
        self.object_versions = types.SimpleNamespace(all=lambda: empty)
        self.objects = types.SimpleNamespace(all=lambda: empty)


class _S3:
    def __init__(self, names):
        self.names = names
        self.deleted: list[str] = []

    def list_buckets(self):
        return {"Buckets": [{"Name": n} for n in self.names]}

    def delete_bucket_policy(self, Bucket):
        return None

    def delete_bucket(self, Bucket):
        self.deleted.append(Bucket)

    def Bucket(self, name):  # noqa: N802 - boto3 resource method name
        return _Bucket(self, name)


def test_keep_buckets_are_never_deleted(monkeypatch):
    monkeypatch.setenv("KEEP_BUCKETS", "ml2-deploy-source-1-us-east-1, ml2-templates")
    s3 = _S3(["ml2-dev-media", "ml2-deploy-source-1-us-east-1", "ml2-templates", "other"])
    ns = _sweep_namespace(s3)
    cleaned, errors = ns["cleanup_s3_buckets"]("ml2")
    assert not errors
    assert sorted(s3.deleted) == ["ml2-dev-media"]


def test_no_keep_buckets_sweeps_every_prefix_bucket(monkeypatch):
    monkeypatch.delenv("KEEP_BUCKETS", raising=False)
    s3 = _S3(["ml2-dev-media", "ml2-dev-logs", "other"])
    ns = _sweep_namespace(s3)
    ns["cleanup_s3_buckets"]("ml2")
    assert sorted(s3.deleted) == ["ml2-dev-logs", "ml2-dev-media"]


def test_keep_buckets_parameter_reaches_the_sweep_lambda():
    doc = _doc()
    assert doc["Parameters"]["KeepBuckets"]["Type"] == "CommaDelimitedList"
    env = doc["Resources"]["CleanupOrphanedResourcesFunction"]["Properties"]["Environment"]
    assert "KEEP_BUCKETS" in env["Variables"]
    assert "!Join [',', !Ref KeepBuckets]" in TEMPLATE.read_text()


def _can_paginate(client, op: str) -> bool:
    try:
        return client.can_paginate(op)
    except KeyError:  # not an operation of this service
        return False


def test_every_get_paginator_names_a_paginated_operation():
    """A ``get_paginator`` on an operation with no paginator raises at run time."""
    text = TEMPLATE.read_text()
    services = set(re.findall(r"make_client(?:_in)?\('([a-z0-9-]+)'", text))
    services |= set(re.findall(r"boto3\.client\('([a-z0-9-]+)'", text))
    clients = {}
    for svc in sorted(services):
        try:
            clients[svc] = boto3.client(
                svc, region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x"
            )
        except Exception:  # noqa: BLE001 - a service this botocore does not know
            continue
    bad = sorted(
        op
        for op in set(re.findall(r"get_paginator\('([a-z_]+)'\)", text))
        if not any(_can_paginate(c, op) for c in clients.values())
    )
    assert not bad, f"no boto3 paginator for: {bad}"

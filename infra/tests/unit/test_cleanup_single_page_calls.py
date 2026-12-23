"""The cleanup sweep reads every page of SQS, KMS, OpenSearch Serverless and CloudFormation lists.

``list_queues``, ``list_aliases``, ``list_collections``, ``list_security_policies``,
``list_access_policies`` and ``list_stack_resources`` return one page per call. The sweep
used to read only the first, so anything on a later page was never deleted. These tests
run the real functions from cicd/medialake-cleanup.yaml against stub clients.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "cicd" / "medialake-cleanup.yaml"
PAGE = 3


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _namespace(resource: str, client) -> dict:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_Loader)
    code = doc["Resources"][resource]["Properties"]["Code"]["ZipFile"]
    fake = types.ModuleType("boto3")
    fake.client = lambda *a, **k: client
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
    return ns


def _pages(items: list, key: str):
    return [{key: items[i : i + PAGE]} for i in range(0, max(len(items), 1), PAGE)]


class _Paginated:
    """Stub: ``get_paginator`` walks all pages, a bare ``list_*`` call returns page one."""

    def __init__(self, op: str, key: str, items: list) -> None:
        self.op, self.key, self.items = op, key, items
        self.deleted: list = []

    def get_paginator(self, name):
        assert name == self.op
        pages = _pages(self.items, self.key)

        class _P:
            def paginate(self, **kwargs):
                yield from pages

        return _P()

    def __getattr__(self, name):
        if name == self.op:
            return lambda **kw: _pages(self.items, self.key)[0]
        raise AttributeError(name)


class _Sqs(_Paginated):
    def __init__(self, urls):
        super().__init__("list_queues", "QueueUrls", urls)

    def delete_queue(self, QueueUrl):
        self.deleted.append(QueueUrl)


class _Kms(_Paginated):
    def __init__(self, aliases):
        super().__init__("list_aliases", "Aliases", aliases)

    def describe_key(self, KeyId):
        return {"KeyMetadata": {"KeyManager": "CUSTOMER", "KeyState": "Enabled"}}

    def schedule_key_deletion(self, KeyId, PendingWindowInDays):
        self.deleted.append(KeyId)


class _Aoss:
    """Hand-driven ``nextToken`` paging, like the real service client."""

    def __init__(self, collections, sec, acc):
        self.data = {
            "list_collections": ("collectionSummaries", collections),
            "list_security_policies": ("securityPolicySummaries", sec),
            "list_access_policies": ("accessPolicySummaries", acc),
        }
        self.deleted: list[str] = []
        self.calls: dict[str, int] = {}

    def _page(self, op, nextToken=None, **kw):
        self.calls[op] = self.calls.get(op, 0) + 1
        key, items = self.data[op]
        start = int(nextToken or 0)
        out = {key: items[start : start + PAGE]}
        if start + PAGE < len(items):
            out["nextToken"] = str(start + PAGE)
        return out

    def list_collections(self, **kw):
        return self._page("list_collections", **kw)

    def list_security_policies(self, **kw):
        return self._page("list_security_policies", **kw)

    def list_access_policies(self, **kw):
        return self._page("list_access_policies", **kw)

    def delete_collection(self, id):
        self.deleted.append(f"coll:{id}")

    def delete_security_policy(self, name, type):
        self.deleted.append(f"sec:{type}:{name}")

    def delete_access_policy(self, name, type):
        self.deleted.append(f"acc:{name}")


def _cleanup_ns(client, service):
    ns = _namespace("CleanupOrphanedResourcesFunction", client)
    ns["get_tagged_names"] = lambda prefix, svc: set()
    ns["make_client"] = lambda svc: client
    return ns


def test_sqs_queues_on_later_pages_are_deleted():
    urls = [f"https://sqs/1/other-{i}" for i in range(5)] + [
        f"https://sqs/1/m2v-{i}" for i in range(7)
    ]
    client = _Sqs(sorted(urls))
    cleaned, errors = _cleanup_ns(client, "sqs")["cleanup_sqs"]("m2v")
    assert not errors
    assert len(client.deleted) == 12  # the stub ignores the prefix filter; all 12 were seen
    assert len(cleaned) == 12


def test_sqs_empty_account():
    client = _Sqs([])
    cleaned, errors = _cleanup_ns(client, "sqs")["cleanup_sqs"]("m2v")
    assert (cleaned, errors) == ([], [])


def test_kms_aliases_on_later_pages_are_scheduled():
    aliases = [{"AliasName": f"alias/other-{i}", "TargetKeyId": f"o{i}"} for i in range(5)]
    aliases += [{"AliasName": f"alias/m2v-{i}", "TargetKeyId": f"k{i}"} for i in range(7)]
    # AWS-managed alias without a target must still be skipped.
    aliases.append({"AliasName": "alias/m2v-none"})
    client = _Kms(aliases)
    cleaned, errors = _cleanup_ns(client, "kms")["cleanup_kms_keys"]("m2v")
    assert not errors
    assert sorted(client.deleted) == sorted(f"k{i}" for i in range(7))
    assert len(cleaned) == 7


def test_aoss_collections_and_policies_on_later_pages_are_deleted():
    coll = [{"name": f"zzz-{i}", "id": f"z{i}"} for i in range(4)]
    coll += [{"name": f"m2v-{i}", "id": f"c{i}"} for i in range(5)]
    sec = [{"name": f"zzz-{i}"} for i in range(4)] + [{"name": f"m2v-s{i}"} for i in range(5)]
    acc = [{"name": f"zzz-{i}"} for i in range(4)] + [{"name": f"m2v-a{i}"} for i in range(5)]
    client = _Aoss(coll, sec, acc)
    ns = _cleanup_ns(client, "aoss")
    ns["pfx"] = lambda p: p
    cleaned, errors = ns["cleanup_opensearch_serverless"]("m2v")
    assert not errors
    assert sorted(d for d in client.deleted if d.startswith("coll:")) == sorted(
        f"coll:c{i}" for i in range(5)
    )
    for kind in ("encryption", "network"):
        assert sorted(d for d in client.deleted if d.startswith(f"sec:{kind}:")) == sorted(
            f"sec:{kind}:m2v-s{i}" for i in range(5)
        )
    assert sorted(d for d in client.deleted if d.startswith("acc:")) == sorted(
        f"acc:m2v-a{i}" for i in range(5)
    )
    assert client.calls["list_collections"] == 3  # 9 items, 3 per page


class _Cfn:
    def __init__(self, resources):
        self.resources = resources

    def get_paginator(self, name):
        assert name == "list_stack_resources"
        pages = _pages(self.resources, "StackResourceSummaries")

        class _P:
            def paginate(self, StackName):
                yield from pages

        return _P()


def test_vpc_found_on_later_page_of_stack_resources():
    res = [{"ResourceType": "AWS::S3::Bucket", "PhysicalResourceId": f"b{i}"} for i in range(7)]
    res.append({"ResourceType": "AWS::EC2::VPC", "PhysicalResourceId": "vpc-123"})
    ns = _namespace("ForceDeleteStacksFunction", _Cfn(res))
    assert ns["find_vpc_id_in_stack"]("stack") == "vpc-123"


def test_vpc_absent_returns_none():
    res = [{"ResourceType": "AWS::S3::Bucket", "PhysicalResourceId": "b"}]
    ns = _namespace("ForceDeleteStacksFunction", _Cfn(res))
    assert ns["find_vpc_id_in_stack"]("stack") is None


# --- S3 ListBuckets -------------------------------------------------------------------
# ListBuckets returns a ContinuationToken when the account holds more buckets than one
# page. Every sweep that walks the account's buckets must follow it.


class _S3:
    """``list_buckets`` pages by ContinuationToken; everything else records the bucket."""

    def __init__(self, names):
        self.names = names
        self.calls = 0
        self.deleted: list[str] = []

    def list_buckets(self, ContinuationToken=None, **kw):
        self.calls += 1
        start = int(ContinuationToken or 0)
        out = {"Buckets": [{"Name": n} for n in self.names[start : start + PAGE]]}
        if start + PAGE < len(self.names):
            out["ContinuationToken"] = str(start + PAGE)
        return out

    # cleanup_s3_buckets
    def delete_bucket_policy(self, Bucket):
        pass

    def delete_bucket(self, Bucket):
        self.deleted.append(Bucket)

    # cleanup_s3_inventory_configs
    def list_bucket_inventory_configurations(self, Bucket, **kw):
        return {"InventoryConfigurationList": [{"Id": "m2v-inv"}], "IsTruncated": False}

    def delete_bucket_inventory_configuration(self, Bucket, Id):
        self.deleted.append(Bucket)

    # cleanup_s3_lifecycle_rules
    def get_bucket_lifecycle_configuration(self, Bucket):
        return {"Rules": [{"ID": "m2v-tier-archive"}]}

    def delete_bucket_lifecycle(self, Bucket):
        self.deleted.append(Bucket)


class _S3Resource:
    class _Bucket:
        class _All:
            def all(self):
                return types.SimpleNamespace(delete=lambda: None)

        object_versions = _All()
        objects = _All()

    def Bucket(self, name):  # noqa: N802 - boto3 resource API
        return self._Bucket()


_BUCKETS = [f"m2v-b{i}" for i in range(8)]


def _s3_ns(client):
    ns = _cleanup_ns(client, "s3")
    ns["make_resource"] = lambda svc: _S3Resource()
    return ns


def test_s3_buckets_on_later_pages_are_deleted():
    client = _S3(list(_BUCKETS))
    cleaned, errors = _s3_ns(client)["cleanup_s3_buckets"]("m2v")
    assert not errors
    assert sorted(client.deleted) == sorted(_BUCKETS)
    assert client.calls == 3  # 8 buckets, 3 per page


def test_s3_inventory_configs_on_buckets_from_later_pages_are_deleted():
    client = _S3(list(_BUCKETS))
    cleaned, errors = _s3_ns(client)["cleanup_s3_inventory_configs"]("m2v")
    assert not errors
    assert sorted(client.deleted) == sorted(_BUCKETS)


def test_s3_lifecycle_rules_on_buckets_from_later_pages_are_deleted():
    client = _S3(list(_BUCKETS))
    cleaned, errors = _s3_ns(client)["cleanup_s3_lifecycle_rules"]("m2v")
    assert not errors
    assert sorted(client.deleted) == sorted(_BUCKETS)


# --- CloudFront OAC, policy and function lists ------------------------------------------
# These CloudFront lists page with Marker / <List>.NextMarker and have no boto3 paginator
# the sweep can rely on, so the sweep must drive the marker itself.

_CF_LISTS = {
    # op: (list key, item builder, delete op)
    "list_origin_access_controls": (
        "OriginAccessControlList",
        lambda i: {"Id": f"oac{i}", "Name": f"m2v-oac{i}"},
        "delete_origin_access_control",
    ),
    "list_cache_policies": (
        "CachePolicyList",
        lambda i: {"CachePolicy": {"Id": f"cp{i}", "CachePolicyConfig": {"Name": f"m2v-cp{i}"}}},
        "delete_cache_policy",
    ),
    "list_origin_request_policies": (
        "OriginRequestPolicyList",
        lambda i: {
            "OriginRequestPolicy": {
                "Id": f"orp{i}",
                "OriginRequestPolicyConfig": {"Name": f"m2v-orp{i}"},
            }
        },
        "delete_origin_request_policy",
    ),
    "list_response_headers_policies": (
        "ResponseHeadersPolicyList",
        lambda i: {
            "ResponseHeadersPolicy": {
                "Id": f"rhp{i}",
                "ResponseHeadersPolicyConfig": {"Name": f"m2v-rhp{i}"},
            }
        },
        "delete_response_headers_policy",
    ),
    "list_functions": (
        "FunctionList",
        lambda i: {"Name": f"m2v-fn{i}"},
        "delete_function",
    ),
}
_CF_COUNT = 7


class _CloudFront:
    def __init__(self):
        self.deleted: dict[str, list] = {op: [] for op in _CF_LISTS}
        self.calls: dict[str, int] = dict.fromkeys(_CF_LISTS, 0)
        for op, (key, build, delete_op) in _CF_LISTS.items():
            setattr(self, op, self._lister(op, key, build))
            setattr(self, delete_op, self._deleter(op))

    def _lister(self, op, key, build):
        def call(Marker=None, **kw):
            self.calls[op] += 1
            start = int(Marker or 0)
            items = [build(i) for i in range(start, min(start + PAGE, _CF_COUNT))]
            body = {"Items": items, "Quantity": len(items)}
            if start + PAGE < _CF_COUNT:
                body["NextMarker"] = str(start + PAGE)
            return {key: body}

        return call

    def _deleter(self, op):
        def call(IfMatch, Id=None, Name=None):
            self.deleted[op].append(Id or Name)

        return call

    def get_paginator(self, name):
        class _P:
            def paginate(self, **kw):
                yield {}

        return _P()

    def __getattr__(self, name):
        if name.startswith(("get_", "describe_")):
            return lambda **kw: {"ETag": "e"}
        raise AttributeError(name)


def test_cloudfront_items_on_later_pages_are_deleted():
    client = _CloudFront()
    cleaned, errors = _cleanup_ns(client, "cloudfront")["cleanup_cloudfront"]("m2v")
    assert not errors
    for op in _CF_LISTS:
        assert len(client.deleted[op]) == _CF_COUNT, op
        assert client.calls[op] == 3, op  # 7 items, 3 per page


# --- Neptune DescribeDBInstances ---------------------------------------------------------


class _NeptuneInstances:
    """``describe_db_instances`` returns page one; the paginator walks every page."""

    def __init__(self, instances):
        self.instances = instances
        self.deleted: list[str] = []

    def describe_db_instances(self, **kw):
        return {"DBInstances": self.instances[:PAGE], "Marker": "more"}

    def get_paginator(self, name):
        outer = self

        class _P:
            def paginate(self, **kw):
                if name == "describe_db_instances":
                    assert kw["Filters"] == [{"Name": "db-cluster-id", "Values": ["m2v-graph"]}]
                    yield from _pages(outer.instances, "DBInstances")
                else:
                    yield {}

        return _P()

    def delete_db_instance(self, DBInstanceIdentifier):
        self.deleted.append(DBInstanceIdentifier)


def test_neptune_instances_on_later_pages_are_deleted():
    instances = [{"DBInstanceIdentifier": f"m2v-i{i}"} for i in range(7)]
    client = _NeptuneInstances(instances)
    ns = _cleanup_ns(client, "neptune")
    ns["_neptune_client"] = lambda: client
    rounds = iter([{"m2v-graph"}])
    ns["list_neptune_clusters"] = lambda prefix: next(rounds, set())
    ns["has_time_budget"] = lambda ctx: False
    cleaned, errors = ns["cleanup_neptune_clusters"]("m2v")
    assert not errors
    assert sorted(client.deleted) == sorted(f"m2v-i{i}" for i in range(7))

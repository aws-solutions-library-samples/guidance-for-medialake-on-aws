"""Fake AWS for the residue package: an in-memory fake of every AWS service it touches.

No boto3 client is ever created. ``World.client`` is the ``client_factory`` handed to
``sweep``/``scan``; every call is recorded so tests can assert on order, region and on
the absence of mutating calls. Account id and names are placeholders.
"""

from __future__ import annotations

from typing import Any

from botocore.exceptions import ClientError

ACCOUNT = "111122223333"
MUTATING = ("delete_", "remove_", "disassociate_", "schedule_", "put_", "update_", "create_")


def client_error(code: str, op: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class FakeClient:
    def __init__(self, world: World, service: str, region: str):
        self._world, self._service, self._region = world, service, region

    def get_paginator(self, name: str):
        outer = self

        class _P:
            def paginate(self, **kw):
                return [getattr(outer, name)(**kw)]

        return _P()

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(**kw):
            return self._world.call(self._service, self._region, name, kw)

        return call


class World:
    """State for one fake account."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        # cloudformation: region -> name -> {status, tags, resources: {physical: (logical, type)}, template}
        self.stacks: dict[str, dict[str, dict]] = {}
        self.waf_acls: dict[tuple, list[dict]] = {}  # (region, scope) -> acls
        self.waf_sets: dict[tuple, list[dict]] = {}
        self.log_groups: dict[str, list[str]] = {}
        self.certs: dict[str, dict[str, dict]] = {}
        self.ssm: dict[str, list[str]] = {}
        self.buses: dict[str, dict[str, dict]] = {}  # region -> name -> {"revoking": bool}
        self.table_buckets: dict[str, dict[str, list[str]]] = {}  # bucket -> ns -> tables
        self.vector_buckets: dict[str, list[str]] = {}
        self.aliases: dict[str, str] = {}
        self.keys: dict[str, dict] = {}
        self.buckets: dict[str, list[tuple]] = {}  # name -> [(key, versionId)]
        self.ddb: list[str] = []
        self.roles: list[str] = []
        self.policies: list[str] = []  # customer managed policy names
        # resourcegroupstaggingapi: region -> [{"ResourceARN": arn, "Tags": {key: value}}]
        self.tagged: dict[str, list[dict]] = {}
        # Stacks CloudFormation still remembers after their deletion, by stack id:
        # region -> stack id -> {physical id: resource status}
        self.deleted_stacks: dict[str, dict[str, dict[str, str]]] = {}
        self.cf_policies: list[dict] = []
        self.distributions: list[dict] = []
        self.failures: dict[tuple, Exception] = {}  # (service, method) -> exception to raise

    # --- plumbing -----------------------------------------------------------------
    def client(self, service: str, region: str | None = None) -> FakeClient:
        return FakeClient(self, service, region or "us-east-1")

    @property
    def mutations(self) -> list[tuple]:
        return [c for c in self.calls if c[2].startswith(MUTATING)]

    def names(self, *, service: str | None = None, prefix: str = "") -> list[str]:
        return [
            c[2]
            for c in self.calls
            if (service is None or c[0] == service) and c[2].startswith(prefix)
        ]

    def call(self, service: str, region: str, name: str, kw: dict):
        self.calls.append((service, region, name, kw))
        if (service, name) in self.failures:
            raise self.failures[(service, name)]
        handler = getattr(self, f"_{service}_{name}", None)
        if handler:
            return handler(region, **kw)
        return {}

    # --- cloudformation -----------------------------------------------------------
    def add_stack(
        self, region, name, status="CREATE_COMPLETE", tags=None, resources=None, template=None
    ):
        self.stacks.setdefault(region, {})[name] = {
            "status": status,
            "tags": tags or {},
            "resources": resources or {},
            "template": template or {"Resources": {}},
        }

    def _cloudformation_list_stacks(self, region, StackStatusFilter=None, NextToken=None):
        return {
            "StackSummaries": [
                {"StackName": n, "StackStatus": s["status"]}
                for n, s in self.stacks.get(region, {}).items()
            ]
        }

    def _cloudformation_describe_stacks(self, region, StackName):
        stack = self.stacks.get(region, {}).get(StackName)
        if stack is None:
            raise client_error("ValidationError")
        return {
            "Stacks": [
                {
                    "StackName": StackName,
                    "Tags": [{"Key": k, "Value": v} for k, v in stack["tags"].items()],
                }
            ]
        }

    def _cloudformation_delete_stack(self, region, StackName, RetainResources=None):
        self.stacks.get(region, {}).pop(StackName, None)

    def _cloudformation_describe_stack_resources(
        self, region, StackName=None, PhysicalResourceId=None
    ):
        out = []
        for name, st in self.stacks.get(region, {}).items():
            if StackName and name != StackName:
                continue
            for physical, (logical, rtype) in st["resources"].items():
                if PhysicalResourceId and physical != PhysicalResourceId:
                    continue
                status = "DELETE_FAILED" if st["status"] == "DELETE_FAILED" else st["status"]
                out.append(
                    {
                        "LogicalResourceId": logical,
                        "PhysicalResourceId": physical,
                        "ResourceStatus": status,
                    }
                )
        if PhysicalResourceId and not out:
            raise client_error("ValidationError")
        return {"StackResources": out}

    def _cloudformation_list_stack_resources(self, region, StackName, NextToken=None):
        # A deleted stack answers by its id for 90 days, each resource with the status
        # its deletion ended in (DELETE_COMPLETE, or DELETE_SKIPPED when retained).
        deleted = self.deleted_stacks.get(region, {}).get(StackName)
        if deleted is not None:
            return {
                "StackResourceSummaries": [
                    {"PhysicalResourceId": physical, "ResourceStatus": status}
                    for physical, status in deleted.items()
                ]
            }
        if StackName not in self.stacks.get(region, {}):
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": f"Stack with id {StackName} does not exist",
                    }
                },
                "ListStackResources",
            )
        st = self.stacks[region][StackName]
        return {
            "StackResourceSummaries": [
                {
                    "LogicalResourceId": lg,
                    "PhysicalResourceId": ph,
                    "ResourceType": tp,
                    "ResourceStatus": "CREATE_COMPLETE",
                }
                for ph, (lg, tp) in st["resources"].items()
            ]
        }

    def _cloudformation_get_template(self, region, StackName, TemplateStage=None):
        return {"TemplateBody": self.stacks[region][StackName]["template"]}

    # --- wafv2 --------------------------------------------------------------------
    def add_acl(self, region, scope, name, associated=None, logging=False):
        self.waf_acls.setdefault((region, scope), []).append(
            {
                "Name": name,
                "Id": f"id-{name}",
                "ARN": f"arn:aws:wafv2:{region}:{ACCOUNT}:{scope.lower()}/webacl/{name}/x",
                "associated": list(associated or []),
                "logging": logging,
            }
        )

    def _wafv2_list_web_acls(self, region, Scope, Limit=100, NextMarker=None):
        return {
            "WebACLs": [
                {k: v for k, v in a.items() if k in ("Name", "Id", "ARN")}
                for a in self.waf_acls.get((region, Scope), [])
            ]
        }

    def _wafv2_list_ip_sets(self, region, Scope, Limit=100, NextMarker=None):
        return {"IPSets": [dict(s) for s in self.waf_sets.get((region, Scope), [])]}

    def _wafv2_get_web_acl(self, region, Name, Scope, Id):
        return {"LockToken": "t"}

    def _wafv2_delete_web_acl(self, region, Name, Scope, Id, LockToken):
        self.waf_acls[(region, Scope)] = [
            a for a in self.waf_acls[(region, Scope)] if a["Name"] != Name
        ]

    def _wafv2_get_ip_set(self, region, Name, Scope, Id):
        return {"LockToken": "t"}

    def _wafv2_delete_ip_set(self, region, Name, Scope, Id, LockToken):
        self.waf_sets[(region, Scope)] = [
            s for s in self.waf_sets[(region, Scope)] if s["Name"] != Name
        ]

    def _find_acl(self, region, arn):
        for (r, _), acls in self.waf_acls.items():
            for a in acls:
                if r == region and a["ARN"] == arn:
                    return a
        return None

    def _wafv2_list_resources_for_web_acl(self, region, WebACLArn, ResourceType):
        acl = self._find_acl(region, WebACLArn)
        return {
            "ResourceArns": list(acl["associated"]) if acl and ResourceType == "API_GATEWAY" else []
        }

    def _wafv2_disassociate_web_acl(self, region, ResourceArn):
        for acls in self.waf_acls.values():
            for a in acls:
                if ResourceArn in a["associated"]:
                    a["associated"].remove(ResourceArn)

    def _wafv2_get_logging_configuration(self, region, ResourceArn):
        acl = self._find_acl(region, ResourceArn)
        if not acl or not acl["logging"]:
            raise client_error("WAFNonexistentItemException")
        return {}

    def _wafv2_delete_logging_configuration(self, region, ResourceArn):
        self._find_acl(region, ResourceArn)["logging"] = False

    # --- logs / acm / ssm ---------------------------------------------------------
    def _logs_describe_log_groups(self, region, logGroupNamePrefix="", nextToken=None):
        return {
            "logGroups": [
                {"logGroupName": g}
                for g in self.log_groups.get(region, [])
                if g.startswith(logGroupNamePrefix)
            ]
        }

    def _logs_delete_log_group(self, region, logGroupName):
        self.log_groups[region].remove(logGroupName)

    def _acm_list_certificates(self, region, NextToken=None):
        return {
            "CertificateSummaryList": [
                {"CertificateArn": a, "DomainName": c["domain"]}
                for a, c in self.certs.get(region, {}).items()
            ]
        }

    def _acm_list_tags_for_certificate(self, region, CertificateArn):
        return {
            "Tags": [
                {"Key": k, "Value": v}
                for k, v in self.certs[region][CertificateArn]["tags"].items()
            ]
        }

    def _acm_describe_certificate(self, region, CertificateArn):
        return {"Certificate": {"InUseBy": self.certs[region][CertificateArn].get("in_use", [])}}

    def _acm_delete_certificate(self, region, CertificateArn):
        del self.certs[region][CertificateArn]

    def _ssm_get_parameters_by_path(self, region, Path, Recursive=True, NextToken=None):
        return {
            "Parameters": [
                {"Name": n}
                for n in self.ssm.get(region, [])
                if n.startswith(Path.rstrip("/") + "/")
            ]
        }

    def _ssm_delete_parameters(self, region, Names):
        self.ssm[region] = [n for n in self.ssm[region] if n not in Names]

    # --- eventbridgev2 ------------------------------------------------------------
    def _eventbridgev2_list_event_buses(self, region, NamePrefix="", NextToken=None):
        return {
            "EventBuses": [
                {"Name": n, "EventBusArn": f"arn:aws:events:{region}:{ACCOUNT}:bus/{n}"}
                for n in self.buses.get(region, {})
                if n.startswith(NamePrefix)
            ]
        }

    def _eventbridgev2_delete_event_bus(self, region, EventBusArn):
        name = EventBusArn.rsplit("/", 1)[-1]
        bus = self.buses[region][name]
        if bus.get("revoking"):
            raise client_error("ConflictException")
        del self.buses[region][name]

    # --- s3tables / s3vectors -----------------------------------------------------
    def _s3tables_list_table_buckets(self, region, prefix="", continuationToken=None):
        return {
            "tableBuckets": [
                {"name": n, "arn": f"arn:aws:s3tables:{region}:{ACCOUNT}:bucket/{n}"}
                for n in self.table_buckets
                if n.startswith(prefix)
            ]
        }

    def _s3tables_get_table_bucket(self, region, tableBucketARN):
        if tableBucketARN.rsplit("/", 1)[-1] not in self.table_buckets:
            raise client_error("NotFoundException")
        return {}

    def _s3tables_list_namespaces(self, region, tableBucketARN, continuationToken=None):
        return {
            "namespaces": [
                {"namespace": [ns]} for ns in self.table_buckets[tableBucketARN.rsplit("/", 1)[-1]]
            ]
        }

    def _s3tables_list_tables(self, region, tableBucketARN, namespace, continuationToken=None):
        return {
            "tables": [
                {"name": t}
                for t in self.table_buckets[tableBucketARN.rsplit("/", 1)[-1]][namespace]
            ]
        }

    def _s3tables_delete_table(self, region, tableBucketARN, namespace, name):
        self.table_buckets[tableBucketARN.rsplit("/", 1)[-1]][namespace].remove(name)

    def _s3tables_delete_namespace(self, region, tableBucketARN, namespace):
        del self.table_buckets[tableBucketARN.rsplit("/", 1)[-1]][namespace]

    def _s3tables_delete_table_bucket(self, region, tableBucketARN):
        del self.table_buckets[tableBucketARN.rsplit("/", 1)[-1]]

    def _s3vectors_list_vector_buckets(self, region, prefix="", nextToken=None):
        return {
            "vectorBuckets": [
                {
                    "vectorBucketName": n,
                    "vectorBucketArn": f"arn:aws:s3vectors:{region}:{ACCOUNT}:bucket/{n}",
                }
                for n in self.vector_buckets
                if n.startswith(prefix)
            ]
        }

    def _s3vectors_list_indexes(self, region, vectorBucketName, nextToken=None):
        return {"indexes": [{"indexName": i} for i in self.vector_buckets[vectorBucketName]]}

    def _s3vectors_delete_index(self, region, vectorBucketName, indexName):
        self.vector_buckets[vectorBucketName].remove(indexName)

    def _s3vectors_delete_vector_bucket(self, region, vectorBucketName):
        del self.vector_buckets[vectorBucketName]

    # --- kms ----------------------------------------------------------------------
    def add_alias(self, alias, key_id, manager="CUSTOMER"):
        self.aliases[alias] = key_id
        self.keys[key_id] = {"KeyManager": manager, "KeyState": "Enabled"}

    def _kms_list_aliases(self, region, Marker=None, KeyId=None):
        return {
            "Aliases": [
                {"AliasName": a, "TargetKeyId": k}
                for a, k in self.aliases.items()
                if KeyId in (None, k)
            ]
        }

    def _kms_delete_alias(self, region, AliasName):
        del self.aliases[AliasName]

    def _kms_describe_key(self, region, KeyId):
        return {"KeyMetadata": dict(self.keys[KeyId])}

    def _kms_schedule_key_deletion(self, region, KeyId, PendingWindowInDays):
        self.keys[KeyId]["KeyState"] = "PendingDeletion"

    # --- s3 -----------------------------------------------------------------------
    def add_bucket(self, name, keys=0, prefixes=("a/", "b/", "c/")):
        objs = []
        for i in range(keys):
            p = prefixes[i % len(prefixes)] if prefixes else ""
            objs.append((f"{p}obj-{i:06d}", f"v{i}"))
        self.buckets[name] = objs

    def _s3_list_buckets(self, region):
        return {"Buckets": [{"Name": n} for n in self.buckets]}

    def _s3_list_object_versions(
        self,
        region,
        Bucket,
        Prefix="",
        Delimiter=None,
        MaxKeys=1000,
        KeyMarker=None,
        VersionIdMarker=None,
    ):
        if Bucket not in self.buckets:
            raise client_error("NoSuchBucket")
        items = sorted(o for o in self.buckets[Bucket] if o[0].startswith(Prefix))
        common, root = [], []
        for o in items:
            rest = o[0][len(Prefix) :]
            if Delimiter and Delimiter in rest:
                cp = Prefix + rest.split(Delimiter, 1)[0] + Delimiter
                if cp not in common:
                    common.append(cp)
            else:
                root.append(o)
        if KeyMarker:
            root = [o for o in root if (o[0], o[1]) > (KeyMarker, VersionIdMarker or "")]
        page = root[:MaxKeys]
        truncated = len(root) > MaxKeys
        out: dict[str, Any] = {
            "Versions": [{"Key": k, "VersionId": v} for k, v in page],
            "CommonPrefixes": [{"Prefix": p} for p in common] if not KeyMarker else [],
            "IsTruncated": truncated,
        }
        if truncated:
            out.update(NextKeyMarker=page[-1][0], NextVersionIdMarker=page[-1][1])
        return out

    def _s3_delete_objects(self, region, Bucket, Delete):
        assert len(Delete["Objects"]) <= 1000
        gone = {(o["Key"], o["VersionId"]) for o in Delete["Objects"]}
        self.buckets[Bucket] = [o for o in self.buckets[Bucket] if o not in gone]
        return {}

    def _s3_delete_bucket(self, region, Bucket):
        del self.buckets[Bucket]

    # --- dynamodb / iam / tagging / cloudfront ------------------------------------
    def _dynamodb_list_tables(self, region, **kw):
        return {"TableNames": list(self.ddb)}

    def _iam_list_roles(self, region, **kw):
        return {"Roles": [{"RoleName": r} for r in self.roles]}

    def _iam_list_policies(self, region, **kw):
        return {
            "Policies": [
                {"PolicyName": p, "Arn": f"arn:aws:iam::{ACCOUNT}:policy/{p}"}
                for p in self.policies
            ]
        }

    # --- resourcegroupstaggingapi ---------------------------------------------------
    def add_tagged(self, region, arn, **tags):
        """A resource the tag index lists. ``stack_id`` / ``stack_name`` are the tags
        CloudFormation puts on what it creates."""
        cfn = {
            "stack_id": "aws:cloudformation:stack-id",
            "stack_name": "aws:cloudformation:stack-name",
        }
        self.tagged.setdefault(region, []).append(
            {"ResourceARN": arn, "Tags": {cfn.get(k, k): v for k, v in tags.items()}}
        )

    def _resourcegroupstaggingapi_get_resources(self, region, TagFilters=None, **kw):
        wanted = {f["Key"]: set(f.get("Values") or []) for f in TagFilters or []}
        found = []
        for entry in self.tagged.get(region, []):
            tags = entry["Tags"]
            if all(tags.get(k) in values for k, values in wanted.items()):
                found.append(
                    {
                        "ResourceARN": entry["ResourceARN"],
                        "Tags": [{"Key": k, "Value": v} for k, v in tags.items()],
                    }
                )
        return {"ResourceTagMappingList": found}

    def _cloudfront_list_cache_policies(self, region, Type=None, Marker=None):
        return {
            "CachePolicyList": {
                "Items": [
                    {"CachePolicy": {"Id": p["id"], "CachePolicyConfig": {"Name": p["name"]}}}
                    for p in self.cf_policies
                ],
                "IsTruncated": False,
            }
        }

    def _cloudfront_list_distributions(self, region, **kw):
        return {"DistributionList": {"Items": self.distributions}}

    def _cloudfront_get_cache_policy(self, region, Id):
        return {"ETag": "e"}

    def _cloudfront_delete_cache_policy(self, region, Id, IfMatch):
        self.cf_policies = [p for p in self.cf_policies if p["id"] != Id]

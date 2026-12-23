"""One function per residue class. See the runner for which phase runs which class.

Phases:
``teardown_start``  empty what CloudFormation will delete but cannot (data stores).
``teardown_end``    final best-effort sweep after every other stack is gone.
``deploy_start``    remove config-like debris of an earlier attempt; data is never
                    emptied here, it is reported as ``blocked`` with a remedy.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .result import STILL_DELETING, Result, error_code, is_access_denied, not_found, paged
from .scope import EDGE_REGION, HOME_REGION_TAG, PREFIX_TAG, Scope, cloudfront_owner_matcher

logger = logging.getLogger(__name__)

TEARDOWN_START = "teardown_start"
TEARDOWN_END = "teardown_end"
DEPLOY_START = "deploy_start"

DEAD_STACK_STATUSES = (
    "ROLLBACK_COMPLETE",
    "ROLLBACK_FAILED",
    "CREATE_FAILED",
    "DELETE_FAILED",
    "REVIEW_IN_PROGRESS",
)
ALL_STACK_STATUSES = [
    "CREATE_IN_PROGRESS",
    "CREATE_FAILED",
    "CREATE_COMPLETE",
    "ROLLBACK_IN_PROGRESS",
    "ROLLBACK_FAILED",
    "ROLLBACK_COMPLETE",
    "DELETE_IN_PROGRESS",
    "DELETE_FAILED",
    "UPDATE_IN_PROGRESS",
    "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
    "UPDATE_COMPLETE",
    "UPDATE_FAILED",
    "UPDATE_ROLLBACK_IN_PROGRESS",
    "UPDATE_ROLLBACK_FAILED",
    "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
    "UPDATE_ROLLBACK_COMPLETE",
    "REVIEW_IN_PROGRESS",
    "IMPORT_IN_PROGRESS",
    "IMPORT_COMPLETE",
    "IMPORT_ROLLBACK_IN_PROGRESS",
    "IMPORT_ROLLBACK_FAILED",
    "IMPORT_ROLLBACK_COMPLETE",
]
_NOT_LIVE_STATUSES = set(DEAD_STACK_STATUSES) | {"DELETE_IN_PROGRESS", "DELETE_COMPLETE"}

S3_BATCH = 1000
S3_WORKERS = 8
_TABLE_NOT_FOUND = ("NotFoundException", "NoSuchBucket", "ResourceNotFoundException")


#: What :meth:`Ctx.stack_resources` answers when CloudFormation would not say.
UNREADABLE = object()


class OutOfBudget(Exception):
    pass


def _sleep(seconds: float) -> None:  # module level so tests can replace it
    time.sleep(seconds)


class Ctx:
    def __init__(
        self,
        scope: Scope,
        c: Callable,
        phase: str,
        budget_seconds: float,
        dry: bool,
        bus_wait_seconds: float = 0,
    ) -> None:
        self.scope, self.c, self.phase, self.dry = scope, c, phase, dry
        self.result = Result()
        self.deadline = time.monotonic() + budget_seconds
        self.bus_wait_seconds = bus_wait_seconds
        self._live: dict[str, list[str]] = {}
        self._stack_resources: dict[tuple[str, str], Any] = {}
        self.edge_pending = False
        self.edge_foreign = False

    @property
    def start(self) -> bool:
        return self.phase == TEARDOWN_START

    @property
    def end(self) -> bool:
        return self.phase == TEARDOWN_END

    @property
    def deploy(self) -> bool:
        return self.phase == DEPLOY_START

    def tick(self) -> None:
        if time.monotonic() >= self.deadline:
            raise OutOfBudget()

    def mutate(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> bool:
        """Call ``fn(*args, **kwargs)`` unless this is a dry run (scan)."""
        if self.dry:
            return False
        fn(*args, **kwargs)
        return True

    def done(self, label: str, name: str) -> None:
        self.result.removed.append(f"{label} {name}")

    def deleting(self, label: str, name: str) -> None:
        self.result.pending.append(f"{label} {name}")

    def _live_names(self, region: str) -> list[str]:
        key = f"all:{region}"
        if key not in self._live:
            cfn = self.c("cloudformation", region)
            self._live[key] = [
                s["StackName"]
                for s in paged(
                    cfn.list_stacks,
                    "StackSummaries",
                    "NextToken",
                    "NextToken",
                    StackStatusFilter=ALL_STACK_STATUSES,
                )
                if s.get("StackStatus") not in _NOT_LIVE_STATUSES
                and s["StackName"] not in self.scope.exclude_stacks
            ]
        return self._live[key]

    def live_stacks(self, region: str) -> list[str]:
        return [n for n in self._live_names(region) if self.scope.matches(n)]

    @property
    def live(self) -> bool:
        return bool(self.live_stacks(self.scope.home_region))

    def owned(self, ids: Iterable[str], region: str) -> bool:
        """True if a live stack of this deployment owns a resource with one of these ids."""
        if not self.live_stacks(region):
            return False
        return owned_by_live_stack(self.c, ids, region)

    def stack_resources(self, stack: str, region: str) -> Any:
        """Physical id to resource status for one stack, named or by id. Asked once.

        CloudFormation answers for a deleted stack too, by its id, for 90 days: a
        resource it deleted is ``DELETE_COMPLETE`` there, one it retained
        ``DELETE_SKIPPED``. ``None`` when it no longer knows the stack, and
        :data:`UNREADABLE` when it would not say, which must never read as "gone".
        """
        key = (region, stack)
        if key not in self._stack_resources:
            try:
                rows = paged(
                    self.c("cloudformation", region).list_stack_resources,
                    "StackResourceSummaries",
                    "NextToken",
                    "NextToken",
                    StackName=stack,
                )
            except Exception as exc:
                gone = error_code(exc) == "ValidationError" and "does not exist" in str(exc)
                if not gone:
                    logger.warning("Cannot list the resources of stack %s: %s", stack, exc)
                self._stack_resources[key] = None if gone else UNREADABLE
            else:
                self._stack_resources[key] = {
                    row["PhysicalResourceId"]: row.get("ResourceStatus") or ""
                    for row in rows
                    if row.get("PhysicalResourceId")
                }
        return self._stack_resources[key]

    def own_ids(self, region: str) -> frozenset[str]:
        """Physical ids of what the stack running this sweep owns (``exclude_stacks``).

        That stack's roles and functions exist while its custom resource runs, carry the
        deployment's names and tags, and are not leftovers. Empty when the stack cannot
        be read: its resources then count as leftovers, never the other way round.
        """
        ids: set[str] = set()
        for stack in self.scope.exclude_stacks:
            resources = self.stack_resources(stack, region)
            if isinstance(resources, dict):
                ids.update(resources)
        return frozenset(ids)

    def prefix_live(self, region: str) -> bool:
        """Any live ``<prefix>-*`` stack in any environment (prefix-only tags cannot tell envs apart)."""
        return any(self.scope.owns(n) for n in self._live_names(region))

    def edge_allowed(self) -> bool:
        """us-east-1 resources go only once the home deployment and its EdgeStack are gone."""
        return not self.scope.has_edge_region or (
            not self.live and not self.edge_pending and not self.edge_foreign
        )


def owned_by_live_stack(c: Callable, ids: Iterable[str], region: str | None = None) -> bool:
    cfn = c("cloudformation", region)
    for ident in ids:
        try:
            owners = (
                cfn.describe_stack_resources(PhysicalResourceId=ident).get("StackResources") or []
            )
        except Exception as exc:
            if error_code(exc) != "ValidationError" and "does not exist" not in str(exc):
                raise
            continue
        for res in owners:
            status = res.get("ResourceStatus") or ""
            if (status.endswith("_COMPLETE") and status != "DELETE_COMPLETE") or (
                status.endswith("_IN_PROGRESS") and status != "DELETE_IN_PROGRESS"
            ):
                return True
    return False


# --- 1. dead stacks, 2. EdgeStack --------------------------------------------------


def _delete_stack(ctx: Ctx, cfn, name: str, status: str, region: str) -> None:
    where = f"{name} ({region})"
    try:
        retain: list[str] = []
        if status == "DELETE_FAILED":
            res = cfn.describe_stack_resources(StackName=name).get("StackResources") or []
            retain = [
                r["LogicalResourceId"] for r in res if r.get("ResourceStatus") == "DELETE_FAILED"
            ]
        kwargs: dict[str, Any] = {"StackName": name}
        if retain:
            kwargs["RetainResources"] = retain
        ctx.mutate(cfn.delete_stack, **kwargs)
    except Exception as exc:
        if not_found(exc):
            return
        if error_code(exc) == "ValidationError":
            ctx.result.block(
                f"stack {where}", f"delete the {status} stack manually: {str(exc)[:120]}"
            )
            return
        raise
    if ctx.dry or ctx.start:
        ctx.done("stack", where)  # teardown_start does not wait for stack deletes
    else:
        ctx.deleting("stack", where)


def cls_dead_stacks(ctx: Ctx) -> None:
    for region in ctx.scope.regions:
        ctx.tick()
        cfn = ctx.c("cloudformation", region)
        for s in paged(
            cfn.list_stacks,
            "StackSummaries",
            "NextToken",
            "NextToken",
            StackStatusFilter=ALL_STACK_STATUSES,
        ):
            name, status = s.get("StackName", ""), s.get("StackStatus", "")
            if not ctx.scope.matches(name):
                continue
            if status == "DELETE_IN_PROGRESS":
                if not ctx.start:
                    ctx.deleting("stack", f"{name} ({region})")
            elif status in DEAD_STACK_STATUSES:
                if status == "DELETE_FAILED" and ctx.start:
                    continue  # retrying a failed delete (RetainResources) is for the late phases
                ctx.tick()
                _delete_stack(ctx, cfn, name, status, region)


def _stack_home_tag(cfn, name: str) -> str | None:
    stacks = cfn.describe_stacks(StackName=name).get("Stacks") or []
    for tag in (stacks[0].get("Tags") if stacks else None) or []:
        if tag.get("Key") == HOME_REGION_TAG:
            return tag.get("Value")
    return None


def cls_edge_stack(ctx: Ctx) -> None:
    """``<prefix>-<env>-EdgeStack`` lives in us-east-1 whatever the home region is. The
    name collides between two homes with the same prefix and env, so only the home-region
    tag says whose it is; a foreign (or untagged) live one is never touched."""
    scope = ctx.scope
    if not scope.has_edge_region or ctx.live:
        return
    cfn = ctx.c("cloudformation", EDGE_REGION)
    for s in paged(
        cfn.list_stacks,
        "StackSummaries",
        "NextToken",
        "NextToken",
        StackStatusFilter=ALL_STACK_STATUSES,
    ):
        name, status = s.get("StackName", ""), s.get("StackStatus", "")
        if not scope.matches(name) or not name.endswith("-EdgeStack"):
            continue
        if status in DEAD_STACK_STATUSES or status == "DELETE_IN_PROGRESS":
            ctx.edge_pending = True  # the dead-stack class deletes/reports it
            continue
        tag = _stack_home_tag(cfn, name)
        if tag != scope.home_region:
            ctx.edge_foreign = True
            ctx.result.info.append(
                f"stack {name} (us-east-1) belongs to home region {tag or 'unknown'}, not {scope.home_region}; kept"
            )
            continue
        ctx.edge_pending = True
        ctx.tick()
        _delete_stack(ctx, cfn, name, status, EDGE_REGION)


# --- 8. CloudFront policies / OAC --------------------------------------------------


def cloudfront_in_use(cf) -> set[str]:
    in_use: set[str | None] = set()
    for page in cf.get_paginator("list_distributions").paginate():
        for dist in (page.get("DistributionList", {}) or {}).get("Items", []) or []:
            default = dist.get("DefaultCacheBehavior") or {}
            in_use.add(default.get("CachePolicyId"))
            in_use.add(default.get("ResponseHeadersPolicyId"))
            for behaviour in (dist.get("CacheBehaviors") or {}).get("Items", []) or []:
                in_use.add(behaviour.get("CachePolicyId"))
                in_use.add(behaviour.get("ResponseHeadersPolicyId"))
            for origin in (dist.get("Origins") or {}).get("Items", []) or []:
                in_use.add(origin.get("OriginAccessControlId"))
    in_use.discard(None)
    in_use.discard("")
    return in_use  # type: ignore[return-value]


def _cloudfront_paged(call, list_key: str, **kwargs):
    marker = None
    while True:
        page = call(**({**kwargs, "Marker": marker} if marker else kwargs))
        listing = page.get(list_key, {}) or {}
        yield from listing.get("Items", []) or []
        if not listing.get("IsTruncated"):
            return
        marker = listing.get("NextMarker")
        if not marker:
            return


def cloudfront_candidates(cf, owns: Callable[[str], bool]) -> tuple[list[dict], list[dict]]:
    in_use = cloudfront_in_use(cf)
    targets: list[dict] = []
    skipped: list[dict] = []

    def consider(kind: str, ident: str, name: str) -> None:
        if not owns(name):
            return
        (skipped if ident in in_use else targets).append({"type": kind, "id": ident, "name": name})

    for item in _cloudfront_paged(cf.list_cache_policies, "CachePolicyList", Type="custom"):
        policy = item.get("CachePolicy", {})
        consider(
            "CachePolicy",
            policy.get("Id", ""),
            (policy.get("CachePolicyConfig") or {}).get("Name", ""),
        )
    for item in _cloudfront_paged(
        cf.list_response_headers_policies, "ResponseHeadersPolicyList", Type="custom"
    ):
        policy = item.get("ResponseHeadersPolicy", {})
        consider(
            "ResponseHeadersPolicy",
            policy.get("Id", ""),
            (policy.get("ResponseHeadersPolicyConfig") or {}).get("Name", ""),
        )
    for item in _cloudfront_paged(cf.list_origin_access_controls, "OriginAccessControlList"):
        consider("OriginAccessControl", item.get("Id", ""), item.get("Name", ""))
    return targets, skipped


def _cloudfront_delete_one(cf, target: dict) -> None:
    kind, ident = target["type"], target["id"]
    if kind == "CachePolicy":
        cf.delete_cache_policy(Id=ident, IfMatch=cf.get_cache_policy(Id=ident)["ETag"])
    elif kind == "ResponseHeadersPolicy":
        cf.delete_response_headers_policy(
            Id=ident, IfMatch=cf.get_response_headers_policy(Id=ident)["ETag"]
        )
    else:
        cf.delete_origin_access_control(
            Id=ident, IfMatch=cf.get_origin_access_control(Id=ident)["ETag"]
        )


def cls_cloudfront_policies(ctx: Ctx) -> None:
    if not ctx.edge_allowed():
        return
    owns = cloudfront_owner_matcher(ctx.scope.prefix, ctx.scope.env)
    cf = ctx.c("cloudfront", EDGE_REGION)
    targets, in_use = cloudfront_candidates(cf, owns)
    for item in in_use:
        ctx.result.info.append(
            f"CloudFront {item['type']} {item['name']} is in use by a distribution; kept"
        )
    for target in targets:
        ctx.tick()
        try:
            ctx.mutate(_cloudfront_delete_one, cf, target)
        except Exception as exc:
            code = error_code(exc)
            if not_found(exc) or code == "NoSuch" + target["type"]:
                continue
            if code in (
                "PreconditionFailed",
                "CachePolicyInUse",
                "ResponseHeadersPolicyInUse",
                "OriginAccessControlInUse",
                "IllegalDelete",
            ):
                ctx.result.info.append(
                    f"CloudFront {target['type']} {target['name']} could not be deleted ({code})"
                )
                continue
            raise
        ctx.done(f"CloudFront {target['type']}", target["name"])


# --- 3/4. WAF ----------------------------------------------------------------------

_WAF_RESOURCE_TYPES = (
    "APPLICATION_LOAD_BALANCER",
    "API_GATEWAY",
    "COGNITO_USER_POOL",
    "APPSYNC",
    "APP_RUNNER_SERVICE",
    "VERIFIED_ACCESS_INSTANCE",
)


def _waf_scopes(ctx: Ctx) -> list[tuple[str, str]]:
    pairs = [("REGIONAL", ctx.scope.home_region)]
    if ctx.edge_allowed():
        pairs.append(("CLOUDFRONT", EDGE_REGION))
    return pairs


def _waf_list(call, key: str, scope: str) -> list:
    items: list = []
    marker = None
    while True:
        page = call(Scope=scope, Limit=100, **({"NextMarker": marker} if marker else {}))
        items.extend(page.get(key) or [])
        marker = page.get("NextMarker")
        if not marker or not page.get(key):
            return items


def _pinned_acls(cf) -> dict[str, str]:
    pinned: dict[str, str] = {}
    for page in cf.get_paginator("list_distributions").paginate():
        for dist in (page.get("DistributionList", {}) or {}).get("Items", []) or []:
            if dist.get("WebACLId"):
                pinned[dist["WebACLId"]] = dist.get("Id", "")
    return pinned


def _delete_waf_object(
    ctx: Ctx, waf, kind: str, scope: str, item: dict, getter: str, deleter: str
) -> bool:
    """Delete an ACL or set with a fresh LockToken, retrying optimistic-lock races."""
    name, ident = item["Name"], item["Id"]
    for _ in range(4):
        try:
            token = getattr(waf, getter)(Name=name, Scope=scope, Id=ident)["LockToken"]
            ctx.mutate(getattr(waf, deleter), Name=name, Scope=scope, Id=ident, LockToken=token)
            return True
        except Exception as exc:
            code = error_code(exc)
            if code == "WAFNonexistentItemException":
                return False
            if code == "WAFOptimisticLockException":
                continue
            if code == "WAFAssociatedItemException":
                ctx.deleting(f"WAF {kind}", f"{name} ({scope})")
                return False
            raise
    ctx.deleting(f"WAF {kind}", f"{name} ({scope})")
    return False


def cls_waf(ctx: Ctx) -> None:
    for waf_scope, region in _waf_scopes(ctx):
        ctx.tick()
        waf = ctx.c("wafv2", region)
        acls = [
            a
            for a in _waf_list(waf.list_web_acls, "WebACLs", waf_scope)
            if ctx.scope.matches(a.get("Name", ""))
        ]
        pinned = (
            _pinned_acls(ctx.c("cloudfront", EDGE_REGION))
            if acls and waf_scope == "CLOUDFRONT"
            else {}
        )
        for acl in acls:
            ctx.tick()
            name, arn = acl["Name"], acl.get("ARN", "")
            if ctx.owned([arn, f"{name}|{acl.get('Id')}|{waf_scope}"], region):
                continue
            if arn in pinned:
                ctx.result.block(
                    f"WAF ACL {name} ({waf_scope})",
                    f"pinned by CloudFront distribution {pinned[arn]}; delete or detach it first",
                )
                continue
            if waf_scope == "REGIONAL":  # 1. disassociate
                for rtype in _WAF_RESOURCE_TYPES:
                    try:
                        arns = (
                            waf.list_resources_for_web_acl(WebACLArn=arn, ResourceType=rtype).get(
                                "ResourceArns"
                            )
                            or []
                        )
                    except Exception as exc:
                        if error_code(exc) in (
                            "WAFInvalidParameterException",
                            "WAFNonexistentItemException",
                        ):
                            continue
                        raise
                    for resource_arn in arns:
                        ctx.mutate(waf.disassociate_web_acl, ResourceArn=resource_arn)
            try:  # 2. logging configuration
                waf.get_logging_configuration(ResourceArn=arn)
                ctx.mutate(waf.delete_logging_configuration, ResourceArn=arn)
            except Exception as exc:
                if error_code(exc) != "WAFNonexistentItemException":
                    raise
            if _delete_waf_object(
                ctx, waf, "ACL", waf_scope, acl, "get_web_acl", "delete_web_acl"
            ):  # 3. the ACL
                ctx.done("WAF ACL", f"{name} ({waf_scope})")
        for kind, lister, key, getter, deleter in (
            ("IP set", "list_ip_sets", "IPSets", "get_ip_set", "delete_ip_set"),
            (
                "regex set",
                "list_regex_pattern_sets",
                "RegexPatternSets",
                "get_regex_pattern_set",
                "delete_regex_pattern_set",
            ),
        ):
            for item in _waf_list(getattr(waf, lister), key, waf_scope):
                if not ctx.scope.matches(item.get("Name", "")):
                    continue
                ctx.tick()
                if _delete_waf_object(ctx, waf, kind, waf_scope, item, getter, deleter):
                    ctx.done(f"WAF {kind}", f"{item['Name']} ({waf_scope})")


def cls_waf_logs(ctx: Ctx) -> None:
    root = f"aws-waf-logs-{ctx.scope.prefix}-"
    for region in ctx.scope.regions:
        if region != ctx.scope.home_region and not ctx.edge_allowed():
            continue
        ctx.tick()
        logs = ctx.c("logs", region)
        for group in paged(
            logs.describe_log_groups, "logGroups", "nextToken", "nextToken", logGroupNamePrefix=root
        ):
            name = group.get("logGroupName", "")
            if (
                not name.startswith(root)
                or not ctx.scope.matches_path(name)
                or ctx.owned([name], region)
            ):
                continue
            ctx.tick()
            try:
                ctx.mutate(logs.delete_log_group, logGroupName=name)
            except Exception as exc:
                if error_code(exc) == "ResourceNotFoundException":
                    continue
                raise
            ctx.done("WAF log group", name)


# --- 6. ACM, 7. SSM ----------------------------------------------------------------


def cls_acm(ctx: Ctx) -> None:
    if ctx.prefix_live(ctx.scope.home_region):
        ctx.result.info.append(
            f"ACM certificates skipped: another {ctx.scope.prefix}-* deployment is live "
            "and the prefix tag cannot tell environments apart"
        )
        return
    for region in ctx.scope.regions:
        if region != ctx.scope.home_region and not ctx.edge_allowed():
            continue
        ctx.tick()
        acm = ctx.c("acm", region)
        for cert in paged(
            acm.list_certificates, "CertificateSummaryList", "NextToken", "NextToken"
        ):
            arn = cert["CertificateArn"]
            tags = {
                t["Key"]: t.get("Value")
                for t in acm.list_tags_for_certificate(CertificateArn=arn).get("Tags") or []
            }
            if tags.get(PREFIX_TAG) != ctx.scope.prefix:
                continue
            detail = acm.describe_certificate(CertificateArn=arn).get("Certificate") or {}
            label = cert.get("DomainName", arn)
            if detail.get("InUseBy"):
                ctx.result.info.append(f"ACM certificate {label} is in use; kept")
                continue
            ctx.tick()
            try:
                ctx.mutate(acm.delete_certificate, CertificateArn=arn)
            except Exception as exc:
                if not_found(exc):
                    continue
                if error_code(exc) == "ResourceInUseException":
                    ctx.result.info.append(f"ACM certificate {label} is in use; kept")
                    continue
                raise
            ctx.done("ACM certificate", label)


def cls_ssm_edge(ctx: Ctx) -> None:
    """``/<prefix>/<env>/edge/*`` in us-east-1 (the EdgeStack's parameters)."""
    scope = ctx.scope
    if not scope.has_edge_region or not ctx.edge_allowed():
        return
    root = f"/{scope.prefix}/{scope.env}/edge"
    ssm = ctx.c("ssm", EDGE_REGION)
    names = [
        p["Name"]
        for p in paged(
            ssm.get_parameters_by_path,
            "Parameters",
            "NextToken",
            "NextToken",
            Path=root,
            Recursive=True,
        )
        if p["Name"].startswith(root + "/")
    ]
    names = [n for n in names if not ctx.owned([n], EDGE_REGION)]
    for i in range(0, len(names), 10):
        ctx.tick()
        chunk = names[i : i + 10]
        ctx.mutate(ssm.delete_parameters, Names=chunk)
        for n in chunk:
            ctx.done("SSM parameter", n)


# --- 9. EventsV2 bus ---------------------------------------------------------------


def cls_buses_v2(ctx: Ctx) -> None:
    client = ctx.c(
        "eventbridgev2", ctx.scope.home_region
    )  # no endpoint in some regions: runner treats as absent
    buses = paged(
        client.list_event_buses,
        "EventBuses",
        "NextToken",
        "NextToken",
        NamePrefix=f"{ctx.scope.prefix}-",
    )
    for bus in buses:
        name = bus["Name"]
        if not ctx.scope.matches(name) or ctx.owned(
            [bus.get("EventBusArn", ""), name], ctx.scope.home_region
        ):
            continue
        ctx.tick()
        wait_until = time.monotonic() + (ctx.bus_wait_seconds if ctx.deploy else 0)
        while True:
            try:
                ctx.mutate(client.delete_event_bus, EventBusArn=bus["EventBusArn"])
            except Exception as exc:
                code = error_code(exc)
                if code == "ResourceNotFoundException":
                    break
                if code not in STILL_DELETING:
                    raise
                # subscribers still being revoked (asynchronous on the service side)
                if ctx.deploy and time.monotonic() < min(wait_until, ctx.deadline):
                    _sleep(10)
                    continue
                if ctx.deploy:
                    ctx.result.block(
                        f"EventsV2 bus {name}",
                        "still revoking subscribers; wait for it to disappear, then redeploy",
                    )
                else:
                    ctx.deleting("EventsV2 bus", name)
                break
            ctx.done("EventsV2 bus", name)
            break


# --- 10. S3 Tables, 11. S3 Vectors -------------------------------------------------


def _table_bucket_arn(scope: Scope, name: str) -> str:
    return f"arn:aws:s3tables:{scope.home_region}:{scope.account}:bucket/{name}"


def cls_s3_tables(ctx: Ctx) -> None:
    scope = ctx.scope
    client = ctx.c("s3tables", scope.home_region)
    buckets = {
        b["name"]: b.get("arn") or _table_bucket_arn(scope, b["name"])
        for b in paged(
            client.list_table_buckets,
            "tableBuckets",
            "continuationToken",
            "continuationToken",
            prefix=f"{scope.prefix}-",
        )
        if scope.matches(b["name"])
    }
    cold = scope.table_bucket_name
    if cold and cold not in buckets and scope.account and not ctx.start:
        # A bucket mid-delete may not be listed but its create still conflicts.
        try:
            client.get_table_bucket(tableBucketARN=_table_bucket_arn(scope, cold))
            ctx.deleting("S3 Tables bucket", cold)
        except Exception as exc:
            if error_code(exc) not in _TABLE_NOT_FOUND:
                raise
    for name, arn in buckets.items():
        if not ctx.start and ctx.owned([arn, name], scope.home_region):
            continue
        ctx.tick()
        tables: list[tuple[str, str]] = []
        namespaces: list[str] = []
        for ns in paged(
            client.list_namespaces,
            "namespaces",
            "continuationToken",
            "continuationToken",
            tableBucketARN=arn,
        ):
            ns_name = (
                ns["namespace"][0] if isinstance(ns.get("namespace"), list) else ns.get("namespace")
            )
            namespaces.append(ns_name)
            for t in paged(
                client.list_tables,
                "tables",
                "continuationToken",
                "continuationToken",
                tableBucketARN=arn,
                namespace=ns_name,
            ):
                tables.append((ns_name, t["name"]))
        if ctx.deploy and tables:
            ctx.result.block(
                f"S3 Tables bucket {name}",
                f"holds {len(tables)} table(s); run teardown for prefix {scope.prefix} or delete the tables",
            )
            continue
        try:
            for ns_name, table in tables:  # 1. tables
                ctx.mutate(client.delete_table, tableBucketARN=arn, namespace=ns_name, name=table)
                ctx.done("S3 table", f"{name}/{ns_name}.{table}")
            for ns_name in namespaces:  # 2. namespaces
                ctx.mutate(client.delete_namespace, tableBucketARN=arn, namespace=ns_name)
                ctx.done("S3 Tables namespace", f"{name}/{ns_name}")
            if ctx.start:
                continue  # the bucket itself is CloudFormation's to delete
            ctx.mutate(client.delete_table_bucket, tableBucketARN=arn)  # 3. the bucket
        except Exception as exc:
            code = error_code(exc)
            if code in _TABLE_NOT_FOUND:
                continue
            if code not in STILL_DELETING:
                raise
            ctx.deleting("S3 Tables bucket", name)
            continue
        if ctx.dry:
            ctx.done("S3 Tables bucket", name)
            continue
        try:
            client.get_table_bucket(tableBucketARN=arn)
            ctx.deleting("S3 Tables bucket", name)  # still listed: deletion is asynchronous
        except Exception as exc:
            if error_code(exc) not in _TABLE_NOT_FOUND:
                raise
            ctx.done("S3 Tables bucket", name)


def cls_s3_vectors(ctx: Ctx) -> None:
    scope = ctx.scope
    client = ctx.c("s3vectors", scope.home_region)
    buckets = [
        b
        for b in paged(
            client.list_vector_buckets,
            "vectorBuckets",
            "nextToken",
            "nextToken",
            prefix=f"{scope.prefix}-",
        )
        if scope.matches(b["vectorBucketName"])
    ]
    for bucket in buckets:
        name = bucket["vectorBucketName"]
        if not ctx.start and ctx.owned(
            [bucket.get("vectorBucketArn", ""), name], scope.home_region
        ):
            continue
        ctx.tick()
        indexes = [
            i["indexName"]
            for i in paged(
                client.list_indexes, "indexes", "nextToken", "nextToken", vectorBucketName=name
            )
        ]
        if ctx.deploy and indexes:
            ctx.result.block(
                f"S3 Vectors bucket {name}",
                f"holds {len(indexes)} index(es); run teardown for prefix {scope.prefix} or delete the indexes",
            )
            continue
        try:
            for index in indexes:  # 1. indexes
                ctx.mutate(client.delete_index, vectorBucketName=name, indexName=index)
                ctx.done("S3 Vectors index", f"{name}/{index}")
            if ctx.start:
                continue
            ctx.mutate(client.delete_vector_bucket, vectorBucketName=name)  # 2. the bucket
        except Exception as exc:
            code = error_code(exc)
            if code in _TABLE_NOT_FOUND:
                continue
            if code not in STILL_DELETING:
                raise
            ctx.deleting("S3 Vectors bucket", name)
            continue
        ctx.done("S3 Vectors bucket", name)


# --- 12. KMS -----------------------------------------------------------------------


def cls_kms_aliases(ctx: Ctx) -> None:
    scope = ctx.scope
    kms = ctx.c("kms", scope.home_region)
    marker = None
    aliases: list[dict] = []
    while True:
        page = kms.list_aliases(**({"Marker": marker} if marker else {}))
        aliases.extend(page.get("Aliases") or [])
        marker = page.get("NextMarker") if page.get("Truncated") else None
        if not marker:
            break
    for alias in aliases:
        full = alias.get("AliasName", "")
        if not full.startswith("alias/") or not scope.matches(full[len("alias/") :]):
            continue
        key_id = alias.get("TargetKeyId")
        if ctx.owned([full] + ([key_id] if key_id else []), scope.home_region):
            continue
        ctx.tick()
        try:  # alias first, key second
            ctx.mutate(kms.delete_alias, AliasName=full)
        except Exception as exc:
            if error_code(exc) == "NotFoundException":
                continue
            raise
        ctx.done("KMS alias", full)
        if not key_id or ctx.dry or not ctx.end:
            continue  # at deploy start data stores may still be blocked: never schedule a key
        try:
            others = kms.list_aliases(KeyId=key_id).get("Aliases") or []
            meta = kms.describe_key(KeyId=key_id)["KeyMetadata"]
            if (
                not others
                and meta.get("KeyManager") == "CUSTOMER"
                and meta.get("KeyState") in ("Enabled", "Disabled")
            ):
                kms.schedule_key_deletion(KeyId=key_id, PendingWindowInDays=7)
                ctx.result.removed.append(f"KMS key {key_id} (deletion scheduled)")
        except Exception as exc:
            if error_code(exc) not in ("NotFoundException", "KMSInvalidStateException"):
                raise


# --- 13. S3 platform buckets -------------------------------------------------------


def _candidate_bucket(scope: Scope, name: str) -> bool:
    if scope.bucket_names:
        return name in scope.bucket_names and scope.matches(name)
    return scope.matches(name)


def _template_policies(cfn, stack: str) -> dict[str, str | None]:
    body = cfn.get_template(StackName=stack, TemplateStage="Original").get("TemplateBody")
    template = json.loads(body) if isinstance(body, str) else (body or {})
    return {
        logical: (res.get("DeletionPolicy") if isinstance(res, dict) else None)
        for logical, res in (template.get("Resources") or {}).items()
    }


def deletable_buckets(ctx: Ctx) -> set[str]:
    """Buckets a live stack will delete itself (DeletionPolicy Delete, or absent which
    CloudFormation treats as Delete), read from the live template. Retain/Snapshot, a
    non-literal policy, an unreadable template or a bucket no stack owns: never emptied."""
    out: set[str] = set()
    cfn = ctx.c("cloudformation", ctx.scope.home_region)
    for stack in ctx.live_stacks(ctx.scope.home_region):
        buckets = {
            r["LogicalResourceId"]: r.get("PhysicalResourceId", "")
            for r in paged(
                cfn.list_stack_resources,
                "StackResourceSummaries",
                "NextToken",
                "NextToken",
                StackName=stack,
            )
            if r.get("ResourceType") == "AWS::S3::Bucket"
            and _candidate_bucket(ctx.scope, r.get("PhysicalResourceId", ""))
            and not str(r.get("ResourceStatus", "")).startswith("DELETE_")
        }
        if not buckets:
            continue
        try:
            policies = _template_policies(cfn, stack)
        except Exception as exc:
            if is_access_denied(exc):
                raise
            ctx.result.info.append(
                f"template of {stack} unreadable ({error_code(exc) or type(exc).__name__}); kept"
            )
            continue
        for logical, physical in buckets.items():
            if policies.get(logical) in (None, "Delete"):
                out.add(physical)
            else:
                ctx.result.info.append(
                    f"S3 bucket {physical} has DeletionPolicy {policies.get(logical)}; kept"
                )
    return out


def _delete_batch(s3, bucket: str, objs: list[dict]) -> tuple[int, list[dict]]:
    resp = s3.delete_objects(Bucket=bucket, Delete={"Objects": objs, "Quiet": True})
    errors = resp.get("Errors") or []
    return len(objs) - len(errors), errors


def _drain(s3, bucket: str, prefix: str, delimiter: str | None, deadline: float) -> dict[str, Any]:
    """Delete every version and delete marker under ``prefix``, 1000 per request."""
    out: dict[str, Any] = {"deleted": 0, "complete": True, "errors": [], "prefixes": []}
    key_marker = version_marker = None
    while True:
        if time.monotonic() >= deadline:
            out["complete"] = False
            return out
        kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": S3_BATCH}
        if delimiter:
            kwargs["Delimiter"] = delimiter
        if key_marker:
            kwargs["KeyMarker"] = key_marker
        if version_marker:
            kwargs["VersionIdMarker"] = version_marker
        page = s3.list_object_versions(**kwargs)
        out["prefixes"].extend(p["Prefix"] for p in page.get("CommonPrefixes") or [])
        objs = [
            {"Key": o["Key"], "VersionId": o["VersionId"]} for o in (page.get("Versions") or [])
        ]
        objs += [
            {"Key": o["Key"], "VersionId": o["VersionId"]}
            for o in (page.get("DeleteMarkers") or [])
        ]
        if objs:
            deleted, errors = _delete_batch(s3, bucket, objs[:S3_BATCH])
            out["deleted"] += deleted
            out["errors"].extend(errors)
        if not page.get("IsTruncated"):
            return out
        key_marker, version_marker = page.get("NextKeyMarker"), page.get("NextVersionIdMarker")


def empty_bucket(s3, bucket: str, deadline: float, workers: int = S3_WORKERS) -> dict[str, Any]:
    """Empty a versioned bucket: root-level keys first, then one worker per top-level
    key prefix. Stops between batches once ``deadline`` (monotonic) passes; the
    caller reports ``complete=False`` as pending and a later run resumes."""
    root = _drain(s3, bucket, "", "/", deadline)
    total, complete, errors = root["deleted"], root["complete"], list(root["errors"])
    prefixes = root["prefixes"]
    if prefixes:
        with ThreadPoolExecutor(max_workers=min(workers, len(prefixes))) as pool:
            for res in pool.map(lambda p: _drain(s3, bucket, p, None, deadline), prefixes):
                total += res["deleted"]
                complete = complete and res["complete"]
                errors.extend(res["errors"])
    return {"deleted": total, "complete": complete, "errors": errors}


def _is_empty(s3, name: str) -> bool | None:
    """True/False, or None when the bucket is gone or lives in another region."""
    try:
        listing = s3.list_object_versions(Bucket=name, MaxKeys=1)
    except Exception as exc:
        code = error_code(exc)
        if code == "NoSuchBucket":
            return None
        if code in ("PermanentRedirect", "AuthorizationHeaderMalformed", "301"):
            return None
        raise
    return not (listing.get("Versions") or listing.get("DeleteMarkers"))


def cls_s3_buckets(ctx: Ctx) -> None:
    scope = ctx.scope
    s3 = ctx.c("s3", scope.home_region)
    names = [
        b["Name"]
        for b in s3.list_buckets().get("Buckets") or []
        if _candidate_bucket(scope, b["Name"])
    ]
    if not names:
        return
    if ctx.start:
        allowed = deletable_buckets(ctx)
        for name in names:
            if name not in allowed:
                continue
            ctx.tick()
            empty = _is_empty(s3, name)
            if empty is None or empty:
                continue
            if ctx.dry:
                ctx.done("S3 bucket (would empty)", name)
                continue
            res = empty_bucket(s3, name, ctx.deadline)
            if res["deleted"]:
                ctx.done("S3 bucket objects", f"{name} ({res['deleted']} versions/markers)")
            if res["errors"]:
                code = (res["errors"][0] or {}).get("Code", "unknown")
                ctx.result.block(
                    f"S3 bucket {name}", f"{len(res['errors'])} object delete(s) failed ({code})"
                )
            elif not res["complete"]:
                ctx.deleting("S3 bucket", f"{name} (emptying; time budget exhausted)")
        return
    for name in names:
        ctx.tick()
        if ctx.owned([name], scope.home_region):
            continue
        empty = _is_empty(s3, name)
        if empty is None:
            continue
        if not empty:
            ctx.result.block(
                f"S3 bucket {name}",
                f"not empty; empty it by hand or run teardown for prefix {scope.prefix}",
            )
            continue
        try:
            ctx.mutate(s3.delete_bucket, Bucket=name)
        except Exception as exc:
            if error_code(exc) == "NoSuchBucket":
                continue
            raise
        ctx.done("S3 bucket", name)


# --- 14. detect-only: DynamoDB, IAM; 15. tagged ------------------------------------


def cls_dynamodb(ctx: Ctx) -> None:
    ddb = ctx.c("dynamodb", ctx.scope.home_region)
    for name in paged(
        ddb.list_tables, "TableNames", "ExclusiveStartTableName", "LastEvaluatedTableName"
    ):
        if ctx.scope.matches(name):
            ctx.result.block(
                f"DynamoDB table {name}",
                f"run teardown for prefix {ctx.scope.prefix} (deletion protection must be disabled first)",
            )


def cls_iam(ctx: Ctx) -> None:
    iam = ctx.c("iam", ctx.scope.home_region)
    # The stack running this sweep made its own roles before it could run, under the
    # deployment's names. They are not leftovers (a fresh deploy could never pass).
    own = ctx.own_ids(ctx.scope.home_region)
    for role in paged(iam.list_roles, "Roles", "Marker", "Marker"):
        name = role["RoleName"]
        if ctx.scope.matches(name) and name not in own:
            ctx.result.block(f"IAM role {name}", f"run teardown for prefix {ctx.scope.prefix}")
    for pol in paged(iam.list_policies, "Policies", "Marker", "Marker", Scope="Local"):
        name = pol["PolicyName"]
        if ctx.scope.matches(name) and name not in own and pol.get("Arn") not in own:
            ctx.result.block(f"IAM policy {name}", f"run teardown for prefix {ctx.scope.prefix}")


_TAG_COVERED = {
    "cloudformation",
    "s3",
    "dynamodb",
    "iam",
    "events",
    "s3tables",
    "s3vectors",
    "wafv2",
    "logs",
    "acm",
    "ssm",
    "cloudfront",
    "kms",
}


_CFN_STACK_NAME = "aws:cloudformation:stack-name"
_CFN_STACK_ID = "aws:cloudformation:stack-id"
_OWN, _DELETED, _RETAINED, _LEFTOVER = "own", "deleted", "retained", "leftover"


def _is_resource(arn: str, physical_id: str) -> bool:
    """Whether a stack's physical id names this ARN (a full ARN, a name or an id)."""
    return arn == physical_id or arn.endswith("/" + physical_id) or arn.endswith(":" + physical_id)


def _has_owned_name(scope: Scope, arn: str) -> bool:
    """Whether the resource is named the way the deployment names what it creates, so
    a new deployment could ask for that very name. A name CloudFormation generated
    (``ApiKeyHmacSecretA7442E33-RwwfYtE3FfLK``) is not."""
    resource = arn.split(":", 5)[-1]
    names = {resource, resource.split(":", 1)[-1], resource.split("/", 1)[-1]}
    names.update(resource.split("/"))
    return any(scope.owns(name) for name in names)


def _tagged_verdict(ctx: Ctx, arn: str, tags: dict, own: frozenset[str], region: str) -> str:
    """What a tagged resource is: the sweep's own, deleted, retained, or a leftover.

    The tag index is not the truth about what exists: it lists a deleted resource for
    hours (a Cognito user pool for days). CloudFormation is, for what it created. It
    tags a resource with its stack's id, and keeps the stack's resource list after the
    stack is deleted. Anything this cannot account for stays a leftover.
    """
    if tags.get(_CFN_STACK_NAME) in ctx.scope.exclude_stacks:
        return _OWN
    if any(_is_resource(arn, physical_id) for physical_id in own):
        return _OWN
    stack_id = tags.get(_CFN_STACK_ID)
    if not stack_id:
        return _LEFTOVER
    stack_region = stack_id.split(":")[3] if stack_id.count(":") >= 5 else region
    resources = ctx.stack_resources(stack_id, stack_region or region)
    if resources is UNREADABLE:
        return _LEFTOVER
    if resources is None:
        # CloudFormation forgets a deleted stack after 90 days, and the tag index
        # forgets a deleted resource long before that: this one outlived its stack.
        status = "DELETE_SKIPPED"
    else:
        status = next(
            (state for physical_id, state in resources.items() if _is_resource(arn, physical_id)),
            "",
        )
    if status == "DELETE_COMPLETE":
        return _DELETED
    # Its stack's deletion left it. Either the template says to keep it (the API key
    # secret: every teardown leaves it), or a forced delete skipped what would not go
    # (a teardown retrying a DELETE_FAILED stack with RetainResources), which leaves an
    # orphan that teardown will never remove. Either way, stopping every later deploy
    # for it is a dead end, so it stops one only when it holds a name the new
    # deployment would ask for.
    if status == "DELETE_SKIPPED" and not _has_owned_name(ctx.scope, arn):
        return _RETAINED
    return _LEFTOVER


def cls_tagged(ctx: Ctx) -> None:
    if ctx.prefix_live(ctx.scope.home_region):
        ctx.result.info.append(
            f"tagged-resource check skipped: another {ctx.scope.prefix}-* deployment is live "
            "and the prefix tag cannot tell environments apart"
        )
        return
    for region in ctx.scope.regions:
        ctx.tick()
        tag = ctx.c("resourcegroupstaggingapi", region)
        own = ctx.own_ids(region)
        found = []
        retained = []
        deleted = 0
        for m in paged(
            tag.get_resources,
            "ResourceTagMappingList",
            "PaginationToken",
            "PaginationToken",
            TagFilters=[{"Key": PREFIX_TAG, "Values": [ctx.scope.prefix]}],
        ):
            arn = m.get("ResourceARN", "")
            parts = arn.split(":")
            if len(parts) > 2 and parts[2] in _TAG_COVERED:
                continue
            tags = {t.get("Key"): t.get("Value") for t in m.get("Tags") or []}
            verdict = _tagged_verdict(ctx, arn, tags, own, region)
            if verdict == _OWN:
                continue
            if verdict == _DELETED:
                deleted += 1
            elif verdict == _RETAINED:
                retained.append(arn)
            else:
                found.append(arn)
        if deleted:
            ctx.result.info.append(
                f"{deleted} deleted resource(s) still listed by the tag index in {region} ignored"
            )
        for arn in retained[:20]:
            ctx.result.info.append(f"left in place by an earlier deployment: {arn}")
        if len(retained) > 20:
            ctx.result.info.append(
                f"{len(retained) - 20} more resource(s) left in place by an earlier deployment "
                f"in {region}"
            )
        for arn in found[:20]:
            ctx.result.block(
                f"tagged resource {arn}",
                f"run teardown for prefix {ctx.scope.prefix}; the tag index can lag a few minutes "
                "behind a finished teardown, so retry if the resource no longer exists",
            )
        if len(found) > 20:
            ctx.result.block(
                f"{len(found) - 20} more tagged resource(s) in {region}",
                f"run teardown for prefix {ctx.scope.prefix}",
            )

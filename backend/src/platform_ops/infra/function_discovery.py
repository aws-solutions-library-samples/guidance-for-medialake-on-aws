"""Find every domain-tagged Lambda function and CloudWatch alarm in the account.

The health page attributes Lambda metrics to a timeline row, and alarm markers to
the same row, by the ``medialake:domain`` tag that infra applies to every function
and alarm (``constructs.core.domain_tags.DomainTagAspect``). This module reads those
tags back with one paged ``tag:GetResources`` call.

**Why tags rather than names.** The previous attribution was a CloudWatch SEARCH on
``{prefix}-{env}-{domain}``. SEARCH matches whole tokens, so ``pipelines`` never
matched ``<prefix>-dev-pipeline-deploy-worker``, and nothing matched a worker named from
its construct id (``<prefix>-dev-applyembeddedmetadatafn``). Those functions fired their
own alarms while their errors reached no row — an alarm marker over a service that
stayed green. A tag is applied where the function is defined, so it cannot drift
from the function the way a name convention can.

Same contract as :mod:`infra.queue_discovery`: cached for five minutes (the
inventory changes only on deploy), filtered by the ``{prefix}-{env}-`` name prefix
because ``GetResources`` is account-wide, and it never raises — a failed read yields
an empty inventory and the composer falls back to the name SEARCH, so losing the
tagging API degrades attribution rather than blanking the page.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, ClassVar

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = [
    "DEFAULT_EXCLUDED_DOMAINS",
    "FUNCTION_DISCOVERY_CACHE_TTL_SECONDS",
    "TAG_DOMAIN",
    "TAG_STACK_ID",
    "FunctionDiscovery",
    "FunctionInventory",
    "TaggedFunction",
]

TAG_DOMAIN = "medialake:domain"

#: Added by CloudFormation to every resource it creates. The stack id embeds a
#: UUID minted when the stack is created and kept across updates, so it is a
#: deployment identity for free: a torn-down and redeployed stack has a new one.
TAG_STACK_ID = "aws:cloudformation:stack-id"

#: Domains tagged for completeness but not shown as a service: build and deploy
#: plumbing (CodeBuild triggers, provider frameworks). Mirrors
#: ``PlatformObservability.DOMAIN_UNATTRIBUTED``; infra passes the authoritative
#: value through ``OBSERVABILITY_EXCLUDED_DOMAINS``.
DEFAULT_EXCLUDED_DOMAINS: tuple[str, ...] = ("build",)

FUNCTION_DISCOVERY_CACHE_TTL_SECONDS = 300

#: Per-function alarm suffixes, as ``BaseLambdaConstruct`` names them. Used only
#: when an alarm carries no tag of its own (an alarm deployed before tagging).
_FUNCTION_ALARM_SUFFIXES = ("-errors", "-throttles")

#: Stack states whose resources exist. Excludes ``DELETE_COMPLETE``: a deleted
#: stack's id is never on a live function, and listing years of them is waste.
_LIVE_STACK_STATUSES = (
    "CREATE_COMPLETE",
    "UPDATE_COMPLETE",
    "UPDATE_ROLLBACK_COMPLETE",
    "IMPORT_COMPLETE",
    "IMPORT_ROLLBACK_COMPLETE",
    "CREATE_IN_PROGRESS",
    "UPDATE_IN_PROGRESS",
    "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
    "UPDATE_ROLLBACK_IN_PROGRESS",
    "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
)

#: ``ServiceAlarms`` names the domain health gauge alarm ``{prefix}-{env}-{domain}-reported-health``.
_REPORTED_HEALTH_SUFFIX = "-reported-health"


@dataclass(frozen=True, slots=True)
class TaggedFunction:
    name: str
    domain: str


@dataclass(frozen=True, slots=True)
class FunctionInventory:
    """Discovered functions and alarms, indexed by domain and by name.

    ``functions`` excludes the excluded domains, since nothing reads metrics for
    them. ``alarm_domains`` keeps every alarm, so attribution can still answer
    "this alarm is build plumbing" with an empty subject rather than a guess.
    """

    functions: tuple[TaggedFunction, ...] = ()
    alarm_domains: dict[str, str] = field(default_factory=dict, hash=False)
    function_domains: dict[str, str] = field(default_factory=dict, hash=False)
    excluded_domains: tuple[str, ...] = DEFAULT_EXCLUDED_DOMAINS
    #: Epoch seconds at which each function's owning stack was created.
    function_created: dict[str, float] = field(default_factory=dict, hash=False)

    def created_at(self, name: str) -> float | None:
        """When the current incarnation of ``name`` came into existence, if known.

        Metrics are keyed by function **name**, so a function deleted and later
        recreated under the same name (a torn-down and redeployed environment)
        inherits its predecessor's history. Anything before this instant belongs
        to that predecessor.
        """
        return self.function_created.get(name)

    def domain_created_at(self, domain: str) -> float | None:
        """The earliest creation among a domain's functions.

        The earliest, not the latest: two functions with the same name cannot
        coexist, so nothing in the window after the first of a domain's stacks was
        created can have come from a previous deployment's function — while
        taking the latest would hide minutes of this deployment's own data.
        """
        times = [t for f in self.functions if f.domain == domain if (t := self.created_at(f.name))]
        return min(times) if times else None

    @property
    def domains(self) -> tuple[str, ...]:
        return tuple(sorted({function.domain for function in self.functions}))

    def for_domain(self, domain: str) -> tuple[str, ...]:
        """Function names attributed to ``domain``, sorted for stable query ids."""
        return tuple(sorted(f.name for f in self.functions if f.domain == domain))

    def domain_for_alarm(self, alarm_name: str, *, name_prefix: str = "") -> str:
        """The domain an alarm belongs to, or ``""`` when it cannot be attributed.

        The alarm's own tag first. Then, for an alarm deployed before tags existed,
        the function it is named after (``{function}-errors``), then the
        reported-health naming. Excluded domains resolve to ``""``: a build alarm is
        real but belongs to no service row.
        """
        domain = self.alarm_domains.get(alarm_name, "")
        if not domain:
            for suffix in _FUNCTION_ALARM_SUFFIXES:
                if alarm_name.endswith(suffix):
                    domain = self.function_domains.get(alarm_name.removesuffix(suffix), "")
                    if domain:
                        break
        if (
            not domain
            and name_prefix
            and alarm_name.startswith(name_prefix)
            and alarm_name.endswith(_REPORTED_HEALTH_SUFFIX)
        ):
            domain = alarm_name.removeprefix(name_prefix).removesuffix(_REPORTED_HEALTH_SUFFIX)
        return "" if domain in self.excluded_domains else domain


class FunctionDiscovery:
    """Lists domain-tagged Lambda functions and alarms via ``tag:GetResources``.

    Args:
        region: Region for the lazily built client.
        tagging_client: Injectable ``resourcegroupstaggingapi`` client.
        excluded_domains: Domains whose functions are not observed as services.
    """

    _cache: ClassVar[dict[tuple, tuple[float, FunctionInventory]]] = {}

    def __init__(
        self,
        *,
        region: str | None = None,
        tagging_client: Any = None,
        excluded_domains: tuple[str, ...] = DEFAULT_EXCLUDED_DOMAINS,
        cloudformation_client: Any = None,
    ) -> None:
        self._region = region
        self._client = tagging_client
        self._cfn = cloudformation_client
        self._excluded = tuple(excluded_domains)

    @property
    def tagging(self) -> Any:
        if self._client is None:
            self._client = boto3.client("resourcegroupstaggingapi", region_name=self._region)
        return self._client

    @property
    def cloudformation(self) -> Any:
        if self._cfn is None:
            self._cfn = boto3.client("cloudformation", region_name=self._region)
        return self._cfn

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()

    def inventory(self, *, name_prefix: str = "") -> FunctionInventory:
        """Every tagged function and alarm whose name starts with ``name_prefix``.

        Never raises; see the module docstring.
        """
        key = (self._region or "", name_prefix, self._excluded)
        entry = type(self)._cache.get(key)
        if entry is not None and (time.monotonic() - entry[0]) <= (
            FUNCTION_DISCOVERY_CACHE_TTL_SECONDS
        ):
            return entry[1]

        try:
            mappings = self._fetch()
        except Exception as exc:  # noqa: BLE001 - degrade to name SEARCH, never fail
            logger.warning(
                "Function discovery failed; falling back to name-based attribution",
                extra={"error": str(exc)},
            )
            return FunctionInventory(excluded_domains=self._excluded)

        functions: dict[str, str] = {}
        alarms: dict[str, str] = {}
        function_stacks: dict[str, str] = {}
        for arn, domain, stack_id in mappings:
            kind, name = _parse_arn(arn)
            if not name or (name_prefix and not name.startswith(name_prefix)):
                continue
            if kind == "function":
                functions[name] = domain
                if stack_id:
                    function_stacks[name] = stack_id
            elif kind == "alarm":
                alarms[name] = domain

        inventory = FunctionInventory(
            functions=tuple(
                TaggedFunction(name=name, domain=domain)
                for name, domain in sorted(functions.items())
                if domain not in self._excluded
            ),
            alarm_domains=alarms,
            function_domains=functions,
            excluded_domains=self._excluded,
            function_created=self._creation_times(function_stacks, name_prefix),
        )
        type(self)._cache[key] = (time.monotonic(), inventory)
        return inventory

    def _creation_times(
        self, function_stacks: dict[str, str], name_prefix: str
    ) -> dict[str, float]:
        """Map each function to its stack's creation time via ``ListStacks``.

        ``ListStacks`` (already granted for deploy markers) returns ``StackId`` and
        ``CreationTime`` for every stack in one paged call, so this costs no
        per-function request and no new permission. Never raises: without creation
        times the page simply shows unclipped history, as it did before.
        """
        if not function_stacks:
            return {}
        try:
            created: dict[str, float] = {}
            paginator = self.cloudformation.get_paginator("list_stacks")
            for page in paginator.paginate(StackStatusFilter=list(_LIVE_STACK_STATUSES)):
                for summary in page.get("StackSummaries", []):
                    if name_prefix and not summary.get("StackName", "").startswith(name_prefix):
                        continue
                    when = summary.get("CreationTime")
                    if hasattr(when, "timestamp"):
                        created[summary["StackId"]] = when.timestamp()
        except Exception as exc:  # noqa: BLE001 - degrade to unclipped history
            logger.warning("Stack creation times unavailable", extra={"error": str(exc)})
            return {}
        return {
            name: created[stack_id]
            for name, stack_id in function_stacks.items()
            if stack_id in created
        }

    def _fetch(self) -> list[tuple[str, str, str]]:
        """``(arn, domain, stack_id)`` for every tagged function and alarm."""
        found: list[tuple[str, str, str]] = []
        token = ""
        while True:
            response = self.tagging.get_resources(
                TagFilters=[{"Key": TAG_DOMAIN}],
                ResourceTypeFilters=["lambda:function", "cloudwatch:alarm"],
                PaginationToken=token,
            )
            for mapping in response.get("ResourceTagMappingList", []):
                arn = mapping.get("ResourceARN") or ""
                tags = {t.get("Key"): t.get("Value", "") for t in mapping.get("Tags", [])}
                domain = (tags.get(TAG_DOMAIN) or "").strip()
                if arn and domain:
                    found.append((arn, domain, tags.get(TAG_STACK_ID, "")))
            token = response.get("PaginationToken") or ""
            if not token:
                break
        return found


def _parse_arn(arn: str) -> tuple[str, str]:
    """``("function" | "alarm" | "", name)`` from a Lambda or CloudWatch alarm ARN.

    ``arn:aws:lambda:r:a:function:NAME[:qualifier]`` and
    ``arn:aws:cloudwatch:r:a:alarm:NAME``. Alarm names may contain colons, so
    everything after the resource type is the name; a function qualifier is dropped.
    Anything else (an SQS ARN from a shared fake, a future resource type) is ignored.
    """
    parts = arn.split(":", 6)
    if len(parts) < 7:
        return "", ""
    service, resource_type, rest = parts[2], parts[5], parts[6]
    if service == "lambda" and resource_type == "function":
        return "function", rest.split(":", 1)[0]
    if service == "cloudwatch" and resource_type == "alarm":
        return "alarm", rest
    return "", ""

"""Scope: whose names are ours, in which region and account.

Only ``<prefix>-<env>-`` style boundaries own a name. A bare ``startswith(prefix)``
would make ``m2`` match ``m2cv6-*`` and ``m21-*``, and ``m2-dev`` match ``m2-dev2-*``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

EDGE_REGION = "us-east-1"
PROTECTED_NAMES = frozenset({"MediaLakeMgmtRole", "MediaLakeMgmtHubRole"})
PREFIX_TAG = "media_lake_resource_prefix"
HOME_REGION_TAG = "media_lake_home_region"

_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9-]+$")
_ENV_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class Scope:
    """One deployment's identity. ``env`` is required: a prefix alone is never enough."""

    def __init__(
        self,
        prefix: str,
        env: str,
        home_region: str = EDGE_REGION,
        account: str | None = None,
        exclude_stacks: Iterable[str] = (),
        bucket_names: Iterable[str] = (),
        table_bucket_name: str | None = None,
        vector_bucket_name: str | None = None,
    ):
        if not isinstance(prefix, str) or len(prefix) < 2 or not _PREFIX_RE.match(prefix):
            raise ValueError(
                f"Refusing prefix {prefix!r}: expected at least 2 lowercase alphanumeric/- characters"
            )
        if not isinstance(env, str) or not _ENV_RE.match(env):
            raise ValueError(f"Refusing environment {env!r}: an environment is required")
        self.prefix = prefix
        self.env = env
        self.home_region = home_region or EDGE_REGION
        self.account = account
        # Stacks that must never be a candidate nor count as a live deployment (the
        # custom resource's own stack is in CREATE_IN_PROGRESS / DELETE_IN_PROGRESS).
        self.exclude_stacks = frozenset(exclude_stacks)
        self.bucket_names = frozenset(bucket_names)
        self.table_bucket_name = table_bucket_name or f"{prefix}-{env}-cold"
        self.vector_bucket_name = vector_bucket_name

    @property
    def regions(self) -> list[str]:
        return (
            [self.home_region]
            if self.home_region == EDGE_REGION
            else [self.home_region, EDGE_REGION]
        )

    @property
    def has_edge_region(self) -> bool:
        return self.home_region != EDGE_REGION

    @property
    def deployment(self) -> str:
        return f"{self.prefix}-{self.env}"

    def owns(self, name: str) -> bool:
        """``<prefix>-``, ``<prefix>_``, ``/<prefix>/`` names; any environment."""
        return owns_name(self.prefix, name)

    def matches(self, name: str) -> bool:
        """Owned and inside this environment."""
        if not name or name in PROTECTED_NAMES or name in self.exclude_stacks:
            return False
        return name.startswith(
            (
                f"{self.prefix}-{self.env}-",
                f"{self.prefix}_{self.env}_",
                f"/{self.prefix}/{self.env}/",
                f"{self.prefix}/{self.env}/",
            )
        )

    def matches_path(self, name: str) -> bool:
        """A log-group or SSM style path: any ``/`` separated segment is ours."""
        if name.startswith("aws-waf-logs-"):
            return self.matches(name[len("aws-waf-logs-") :])
        return any(self.matches(seg) for seg in name.split("/") if seg)


def owns_name(prefix: str, name: str) -> bool:
    return (
        bool(name)
        and name not in PROTECTED_NAMES
        and name.startswith((f"{prefix}-", f"{prefix}_", f"/{prefix}/", f"{prefix}/"))
    )


def cloudfront_owner_matcher(prefix: str, environment: str) -> Callable[[str], bool]:
    """CloudFront names come as ``m2-dev-UIStack-x`` and as the squashed ``m2devUIStackx``
    CloudFormation generates. The squashed form needs at least four characters and a
    capital letter after it, so ``m2dev2UI`` and ``m2dev-x`` are other deployments."""
    owned: tuple[str, ...] = tuple(f"{prefix}{sep}{environment}{sep}" for sep in ("-", "_", "/"))
    squashed = f"{prefix}{environment}"
    if len(squashed) < 4:
        squashed = ""

    def owns(name: str) -> bool:
        if name.startswith(owned):
            return True
        return (
            bool(squashed)
            and name.startswith(squashed)
            and (len(name) == len(squashed) or name[len(squashed)].isupper())
        )

    return owns

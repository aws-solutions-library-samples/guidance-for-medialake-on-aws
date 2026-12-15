"""Network configuration: deploy into an existing VPC (design: existing-vpc.md).

Leaving ``network`` out of an environment keeps today's behaviour: ``CoreStack``
creates its own VPC with every endpoint and a flow log. With ``existing_vpc`` set,
Media Lake is deployed into the customer's VPC and private subnets, and either uses
the customer's isolated model subnets or creates them.

Only the shape is checked here (no AWS access). Whether the ids exist, sit in
distinct AZs, have egress and leave room for model subnets is checked against the
account by ``scripts/validate-config.py`` and, at deploy time, by ``CoreStack``'s
network lookup, both through ``infra/lambdas/network_lookup/checks.py``.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from constants import VpcEndpoints as _VpcEndpoints

_VPC_ID_RE = re.compile(r"^vpc-[0-9a-f]{8,17}$")
_SUBNET_ID_RE = re.compile(r"^subnet-[0-9a-f]{8,17}$")

#: Subnet counts a deployment accepts. Two is the minimum OpenSearch zone awareness
#: and a Neptune subnet group need; three matches a Media Lake-created VPC.
MIN_SUBNETS = 2
MAX_SUBNETS = 3

#: Standard VPC endpoints, by config key. Gateway endpoints attach to the private
#: subnets' route tables; interface endpoints are placed in the private subnets with
#: private DNS. ``endpoints: true`` means "every key in this table". A Media
#: Lake-created VPC always has them.
ENDPOINT_SERVICES: dict[str, str] = {
    "s3": "gateway",
    "dynamodb": "gateway",
    "secrets_manager": "interface",
    "eventbridge": "interface",
    "eventbridge_v2": "interface",
}

#: Additional interface endpoints, off by default: one for every other AWS service a
#: workload in the private subnets calls (``constants.VpcEndpoints``). ``all: true``
#: turns every one on; a key set to true or false overrides it for that service.
EXTRA_ENDPOINT_SERVICES: dict[str, str] = dict.fromkeys(_VpcEndpoints.EXTRA, "interface")

#: The mapping key (and the short form) that turns every additional endpoint on.
ALL_KEY = "all"


class EndpointsConfig(BaseModel):
    """Which VPC endpoints Media Lake creates, per service.

    Written in deploy-config.yaml as ``true`` (the standard endpoints, the default),
    ``false`` (none), ``all`` (the standard and every additional endpoint) or a mapping
    of service to bool. Every form is normalized into this per-service model, so
    nothing downstream sees the short forms.

    In a mapping, a standard service left out is created. An additional service left
    out follows ``all`` (default false), so ``{all: true, cost_explorer: false}`` is
    "every endpoint but Cost Explorer" and ``{sqs: true, kms: true}`` is "the standard
    endpoints plus these two".
    """

    # Additional services are kept as extra fields (see ``_expand_short_forms``, which
    # rejects any key that is not a service), so the table in ``constants`` is the one
    # list of them.
    model_config = ConfigDict(extra="allow")

    s3: bool = True
    dynamodb: bool = True
    secrets_manager: bool = True
    eventbridge: bool = True
    eventbridge_v2: bool = True
    all: bool = False

    @model_validator(mode="before")
    @classmethod
    def _expand_short_forms(cls, value: Any) -> Any:
        if isinstance(value, bool):
            return dict.fromkeys(ENDPOINT_SERVICES, value)
        if isinstance(value, str) and value.strip().lower() == ALL_KEY:
            return {ALL_KEY: True}
        if isinstance(value, dict):
            known = {*ENDPOINT_SERVICES, *EXTRA_ENDPOINT_SERVICES, ALL_KEY}
            unknown = sorted(set(value) - known)
            if unknown:
                raise ValueError(
                    f"network.endpoints: unknown service(s) {unknown}; "
                    f"supported: {sorted(ENDPOINT_SERVICES)}, '{ALL_KEY}' and the additional "
                    f"endpoints {sorted(EXTRA_ENDPOINT_SERVICES)}"
                )
            not_bool = sorted(
                k
                for k in set(value) & set(EXTRA_ENDPOINT_SERVICES)
                if not isinstance(value[k], bool)
            )
            if not_bool:
                raise ValueError(f"network.endpoints: {not_bool} must be true or false")
        return value

    def enabled(self) -> list[str]:
        """Standard services Media Lake creates an endpoint for, in table order."""
        return [name for name in ENDPOINT_SERVICES if getattr(self, name)]

    def enabled_extra(self) -> list[str]:
        """Additional services Media Lake creates an endpoint for, in table order."""
        chosen = self.model_extra or {}
        return [name for name in EXTRA_ENDPOINT_SERVICES if chosen.get(name, self.all)]

    @property
    def sets_standard(self) -> bool:
        """Whether the config names a standard endpoint (``true``, ``false`` or a key)."""
        return bool(self.model_fields_set & set(ENDPOINT_SERVICES))


class ExistingVpcConfig(BaseModel):
    """A customer-owned VPC and the subnets Media Lake uses in it."""

    model_config = ConfigDict(extra="forbid")

    vpc_id: str = Field(..., description="The customer VPC, e.g. vpc-0abc1234def567890")
    private_subnet_ids: list[str] = Field(
        ...,
        description=(
            "2 or 3 private subnets in distinct AZs, each with IPv4 internet egress "
            "(NAT gateway, Transit Gateway, firewall or similar)."
        ),
    )
    model_subnet_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Isolated subnets for runtime models, one per private-subnet AZ. Empty: Media "
            "Lake creates them in this VPC."
        ),
    )
    model_subnet_cidrs: list[str] = Field(
        default_factory=list,
        description=(
            "CIDRs for Media Lake-created model subnets, one per private subnet. Empty: "
            "free blocks of model_subnet_mask are picked from the VPC's CIDRs."
        ),
    )
    model_subnet_mask: int = Field(
        24, ge=24, le=28, description="Size of auto-picked model subnet blocks (/24 to /28)."
    )

    @field_validator("vpc_id")
    @classmethod
    def _vpc_id(cls, v: str) -> str:
        if not _VPC_ID_RE.match(v):
            raise ValueError(f"network.existing_vpc.vpc_id must look like vpc-0abc..., got '{v}'")
        return v

    @field_validator("private_subnet_ids", "model_subnet_ids")
    @classmethod
    def _subnet_ids(cls, v: list[str], info: Any) -> list[str]:
        bad = [s for s in v if not _SUBNET_ID_RE.match(s)]
        if bad:
            raise ValueError(
                f"network.existing_vpc.{info.field_name}: not subnet ids: {bad} "
                "(expected subnet-0abc...)"
            )
        if len(set(v)) != len(v):
            raise ValueError(f"network.existing_vpc.{info.field_name} lists a subnet twice")
        return v

    @model_validator(mode="after")
    def _counts_and_cidrs(self) -> ExistingVpcConfig:
        n = len(self.private_subnet_ids)
        if not MIN_SUBNETS <= n <= MAX_SUBNETS:
            raise ValueError(
                f"network.existing_vpc.private_subnet_ids needs {MIN_SUBNETS} or "
                f"{MAX_SUBNETS} subnets in distinct AZs, got {n}"
            )
        if self.model_subnet_ids and len(self.model_subnet_ids) != n:
            raise ValueError(
                "network.existing_vpc.model_subnet_ids needs one subnet per private subnet "
                f"AZ ({n}), got {len(self.model_subnet_ids)}"
            )
        both = sorted(set(self.private_subnet_ids) & set(self.model_subnet_ids))
        if both:
            raise ValueError(
                f"network.existing_vpc: {both} listed as both a private and a model subnet"
            )
        if self.model_subnet_cidrs:
            if self.model_subnet_ids:
                raise ValueError(
                    "network.existing_vpc: model_subnet_cidrs is only used when Media Lake "
                    "creates the model subnets; remove it or remove model_subnet_ids"
                )
            if len(self.model_subnet_cidrs) != n:
                raise ValueError(
                    f"network.existing_vpc.model_subnet_cidrs needs one CIDR per private "
                    f"subnet ({n}), got {len(self.model_subnet_cidrs)}"
                )
            nets = []
            for raw in self.model_subnet_cidrs:
                try:
                    net = ipaddress.IPv4Network(raw, strict=True)
                except ValueError as e:
                    raise ValueError(
                        f"network.existing_vpc.model_subnet_cidrs: '{raw}' is not an IPv4 "
                        f"network CIDR ({e})"
                    ) from e
                if not 16 <= net.prefixlen <= 28:
                    raise ValueError(
                        f"network.existing_vpc.model_subnet_cidrs: '{raw}' must be /16 to /28"
                    )
                nets.append(net)
            for i, a in enumerate(nets):
                for b in nets[i + 1 :]:
                    if a.overlaps(b):
                        raise ValueError(
                            f"network.existing_vpc.model_subnet_cidrs: {a} and {b} overlap"
                        )
        return self

    @property
    def subnet_count(self) -> int:
        return len(self.private_subnet_ids)

    @property
    def creates_model_subnets(self) -> bool:
        return not self.model_subnet_ids


class NetworkConfig(BaseModel):
    """Per-environment network settings. Omit to let Media Lake create its own VPC."""

    model_config = ConfigDict(extra="forbid")

    existing_vpc: ExistingVpcConfig | None = Field(
        None, description="Deploy into this customer VPC instead of creating one."
    )
    endpoints: EndpointsConfig = Field(
        default_factory=EndpointsConfig,
        description=(
            "true (default: the standard endpoints), false (none), all (the standard and "
            "every additional endpoint) or per service."
        ),
    )
    flow_logs: bool | None = Field(
        None,
        description=(
            "VPC flow log on the customer VPC (default false). A Media Lake-created VPC "
            "always has one."
        ),
    )

    @model_validator(mode="after")
    def _existing_only(self) -> NetworkConfig:
        # model_fields_set holds the fields the user wrote, so a new-VPC config that
        # sets either is rejected rather than silently ignored. The additional
        # endpoints are the exception: they are a choice in both kinds of VPC.
        if self.existing_vpc is not None:
            return self
        explicit = []
        if "endpoints" in self.model_fields_set and self.endpoints.sets_standard:
            explicit.append("endpoints")
        if "flow_logs" in self.model_fields_set:
            explicit.append("flow_logs")
        if explicit:
            raise ValueError(
                f"network.{' and network.'.join(explicit)} only apply with "
                "network.existing_vpc; a Media Lake-created VPC always gets the standard "
                f"endpoints ({', '.join(ENDPOINT_SERVICES)}) and a flow log. Without "
                f"existing_vpc, network.endpoints may only be '{ALL_KEY}' or a mapping of "
                f"'{ALL_KEY}' and additional endpoints"
            )
        return self

    @property
    def uses_existing_vpc(self) -> bool:
        return self.existing_vpc is not None

    @property
    def subnet_count(self) -> int:
        return self.existing_vpc.subnet_count if self.existing_vpc else MAX_SUBNETS

    @property
    def flow_logs_enabled(self) -> bool:
        if self.existing_vpc is None:
            return True
        return bool(self.flow_logs)

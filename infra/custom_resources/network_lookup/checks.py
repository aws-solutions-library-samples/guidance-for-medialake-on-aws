"""Network checks for deploying into an existing VPC.

One module, two callers (existing-VPC design):

* the ``NetworkLookup`` custom resource in ``CoreStack``, which feeds it boto3 responses
  at deploy time and fails the stack on any ``fail`` finding;
* ``scripts/validate-config.py``, which feeds it AWS CLI JSON before a deploy.

So a config that passes ``make validate-config`` passes the deploy-time lookup, unless
the account changes in between. Everything here is pure Python with no AWS SDK: AWS
access goes through :func:`collect`, which takes a ``call(operation, params)`` function
returning the full (already paginated) response of an EC2 API operation.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

PASS, WARN, FAIL = "pass", "warn", "fail"
_ORDER = {PASS: 0, WARN: 1, FAIL: 2}

#: Endpoint config key -> (service-name suffix, endpoint type). The suffix is appended to
#: ``com.amazonaws.<region>.``. Kept in step with ``network_models.ENDPOINT_SERVICES``
#: (a test checks they list the same keys).
ENDPOINT_SERVICE_NAMES: dict[str, tuple[str, str]] = {
    "s3": ("s3", "Gateway"),
    "dynamodb": ("dynamodb", "Gateway"),
    "secrets_manager": ("secretsmanager", "Interface"),
    "eventbridge": ("events", "Interface"),
    "eventbridge_v2": ("eventsv2", "Interface"),
}

#: Additional interface endpoints (off by default), config key -> service-name suffix.
#: Kept in step with ``constants.VpcEndpoints.EXTRA`` (a test checks they are equal):
#: this module runs in the lookup Lambda, which cannot import ``constants``.
EXTRA_ENDPOINT_SERVICE_NAMES: dict[str, str] = {
    "sqs": "sqs",
    "kms": "kms",
    "sts": "sts",
    "step_functions": "states",
    "lambda_api": "lambda",
    "bedrock": "bedrock",
    "bedrock_runtime": "bedrock-runtime",
    "bedrock_agent": "bedrock-agent",
    "bedrock_agent_runtime": "bedrock-agent-runtime",
    "bedrock_agentcore": "bedrock-agentcore",
    "bedrock_agentcore_control": "bedrock-agentcore-control",
    "bedrock_agentcore_gateway": "bedrock-agentcore.gateway",
    "athena": "athena",
    "glue": "glue",
    "s3_tables": "s3tables",
    "s3_vectors": "s3vectors",
    "scheduler": "scheduler",
    "ssm": "ssm",
    "location_maps": "geo.maps",
    "location_places": "geo.places",
    "rekognition": "rekognition",
    "cloudwatch_logs": "logs",
    "cloudwatch_metrics": "monitoring",
    "sagemaker_runtime": "sagemaker.runtime",
    "cloudformation": "cloudformation",
    "tagging": "tagging",
    "cost_explorer": "ce",
    "ecr_api": "ecr.api",
    "ecr_docker": "ecr.dkr",
    "ecs": "ecs",
    "ecs_agent": "ecs-agent",
    "ecs_telemetry": "ecs-telemetry",
}

#: Public IPv4 addresses used to decide which route a subnet's internet traffic takes.
#: Longest-prefix match on each (as the VPC router does) finds the egress route even
#: when the default is split (``0.0.0.0/1`` + ``128.0.0.0/1``) or when a more specific
#: route sends part of the address space elsewhere. They span both halves of IPv4 and
#: include addresses inside AWS public ranges, where the AWS APIs Media Lake calls live.
PUBLIC_PROBES = (
    "1.1.1.1",
    "3.5.0.1",
    "13.32.0.1",
    "52.94.0.1",
    "54.239.0.1",
    "99.77.0.1",
    "129.0.0.1",
    "176.32.96.1",
    "205.251.192.1",
)

#: Ports checked in network ACLs: outbound HTTPS, and return traffic to the ephemeral
#: range Lambda and Batch use.
_HTTPS = 443
_EPHEMERAL = (1024, 32768, 65535)


@dataclass(frozen=True)
class Finding:
    level: str
    check: str
    subject: str
    message: str
    fix: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "level": self.level,
            "check": self.check,
            "subject": self.subject,
            "message": self.message,
            "fix": self.fix,
        }


@dataclass(frozen=True)
class NetworkInputs:
    """The ``network.existing_vpc`` config, plus what identifies this deployment."""

    region: str
    vpc_id: str
    private_subnet_ids: list[str]
    model_subnet_ids: list[str] = field(default_factory=list)
    model_subnet_cidrs: list[str] = field(default_factory=list)
    model_subnet_mask: int = 24
    #: ``models_use_private_subnets``: models run in the private subnets, so no model
    #: subnets are resolved or allocated.
    models_use_private_subnets: bool = False
    endpoints: list[str] = field(default_factory=list)
    #: This deployment's ``media_lake_resource_prefix`` / ``media_lake_env`` tag values,
    #: which ``app.py`` puts on every taggable resource. Resources carrying both are this
    #: deployment's own (created on an earlier run), so a re-run neither reports its own
    #: endpoints as conflicts nor moves its own model subnets.
    resource_prefix: str = ""
    environment: str = ""

    def owns(self, resource: dict[str, Any]) -> bool:
        if not (self.resource_prefix and self.environment):
            return False
        tags = {t.get("Key"): t.get("Value") for t in resource.get("Tags", [])}
        return (
            tags.get(OWNER_PREFIX_TAG) == self.resource_prefix
            and tags.get(OWNER_ENV_TAG) == self.environment
        )


#: Tags ``app.py`` applies to every taggable resource of a deployment.
OWNER_PREFIX_TAG = "media_lake_resource_prefix"
OWNER_ENV_TAG = "media_lake_env"
#: Extra tag CoreStack puts on the model subnets it creates.
MODEL_SUBNET_TAG = "medialake:model-subnet"
#: Smallest private subnet that may also host runtime models
#: (``models_use_private_subnets``). Kept in step with
#: ``constants.VPC.SHARED_SUBNET_SMALLEST_MASK`` (a test checks they are equal).
SHARED_SUBNET_SMALLEST_MASK = 26


@dataclass
class NetworkFacts:
    """What the account says about the VPC: raw EC2 describe-call shapes."""

    vpc: dict[str, Any] | None
    dns_support: bool = True
    dns_hostnames: bool = True
    #: True when the VPC's DHCP options name DNS servers other than AmazonProvidedDNS.
    custom_dns: bool = False
    subnets: list[dict[str, Any]] = field(default_factory=list)
    route_tables: list[dict[str, Any]] = field(default_factory=list)
    vpc_endpoints: list[dict[str, Any]] = field(default_factory=list)
    nat_gateways: list[dict[str, Any]] = field(default_factory=list)
    network_acls: list[dict[str, Any]] = field(default_factory=list)
    #: Transit Gateway id -> ``"active"``, ``"blackhole"``, ``"none"`` (no route for
    #: public IPv4 in the TGW route table this VPC's attachment uses) or
    #: ``"unreadable"`` (another account's TGW, or no permission).
    tgw_routes: dict[str, str] = field(default_factory=dict)
    #: Security groups of the VPC's interface endpoints, by group id.
    security_groups: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    #: In config order: ``{"subnet_id", "az", "route_table_id", "cidr"}``.
    private: list[dict[str, str]] = field(default_factory=list)
    #: Supplied model subnets, in config order (empty when Media Lake creates them).
    model: list[dict[str, str]] = field(default_factory=list)
    #: CIDRs for Media Lake-created model subnets, aligned with ``private``.
    model_cidrs: list[str] = field(default_factory=list)
    vpc_cidrs: list[str] = field(default_factory=list)

    def add(self, level: str, check: str, subject: str, message: str, fix: str = "") -> None:
        self.findings.append(Finding(level, check, subject, message, fix))

    @property
    def failed(self) -> list[Finding]:
        return [f for f in self.findings if f.level == FAIL]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == WARN]

    @property
    def ok(self) -> bool:
        return not self.failed


# --------------------------------------------------------------------------------------
# Collecting facts
# --------------------------------------------------------------------------------------

Call = Callable[[str, dict[str, Any]], dict[str, Any]]


def collect(call: Call, vpc_id: str) -> NetworkFacts:
    """Read everything :func:`evaluate` needs about ``vpc_id``.

    ``call(operation, params)`` runs one EC2 operation (PascalCase name and parameters,
    as in the API reference) and returns its whole response. A VPC that does not exist
    yields ``NetworkFacts(vpc=None)``; any other error propagates, so a missing
    permission is reported as an error rather than as a passing check.
    """
    try:
        vpcs = call("DescribeVpcs", {"VpcIds": [vpc_id]}).get("Vpcs", [])
    except Exception as e:  # noqa: BLE001 - only the not-found case is a finding
        if "InvalidVpcID.NotFound" in str(e) or "InvalidVpcID.Malformed" in str(e):
            return NetworkFacts(vpc=None)
        raise
    if not vpcs:
        return NetworkFacts(vpc=None)
    vpc = vpcs[0]
    by_vpc = {"Filters": [{"Name": "vpc-id", "Values": [vpc_id]}]}

    def attribute(name: str) -> bool:
        resp = call("DescribeVpcAttribute", {"VpcId": vpc_id, "Attribute": name})
        key = name[0].upper() + name[1:]
        return bool(resp.get(key, {}).get("Value"))

    custom_dns = False
    dhcp_id = vpc.get("DhcpOptionsId")
    if dhcp_id and dhcp_id != "default":
        sets = call("DescribeDhcpOptions", {"DhcpOptionsIds": [dhcp_id]}).get("DhcpOptions", [])
        for conf in sets[0].get("DhcpConfigurations", []) if sets else []:
            if conf.get("Key") == "domain-name-servers":
                values = [v.get("Value") for v in conf.get("Values", [])]
                custom_dns = any(v != "AmazonProvidedDNS" for v in values)

    route_tables = call("DescribeRouteTables", by_vpc).get("RouteTables", [])
    tgw_ids = sorted(
        {
            r["TransitGatewayId"]
            for rt in route_tables
            for r in rt.get("Routes", [])
            if r.get("TransitGatewayId")
        }
    )
    vpc_endpoints = call("DescribeVpcEndpoints", by_vpc).get("VpcEndpoints", [])
    group_ids = sorted(
        {g["GroupId"] for e in vpc_endpoints for g in e.get("Groups", []) if g.get("GroupId")}
    )
    security_groups = {}
    if group_ids:
        security_groups = {
            g["GroupId"]: g
            for g in call("DescribeSecurityGroups", {"GroupIds": group_ids}).get(
                "SecurityGroups", []
            )
        }
    return NetworkFacts(
        vpc=vpc,
        dns_support=attribute("enableDnsSupport"),
        dns_hostnames=attribute("enableDnsHostnames"),
        custom_dns=custom_dns,
        subnets=call("DescribeSubnets", by_vpc).get("Subnets", []),
        route_tables=route_tables,
        vpc_endpoints=vpc_endpoints,
        security_groups=security_groups,
        nat_gateways=call("DescribeNatGateways", {"Filter": by_vpc["Filters"]}).get(
            "NatGateways", []
        ),
        network_acls=call("DescribeNetworkAcls", by_vpc).get("NetworkAcls", []),
        tgw_routes={tgw: _tgw_route_state(call, vpc_id, tgw) for tgw in tgw_ids},
    )


def _tgw_route_state(call: Call, vpc_id: str, tgw_id: str) -> str:
    """How the TGW route table this VPC's attachment uses handles public IPv4.

    Any error (the TGW belongs to another account, or no permission) is
    ``"unreadable"``: the deploy-time egress probe decides those.
    """
    try:
        attachments = call(
            "DescribeTransitGatewayAttachments",
            {
                "Filters": [
                    {"Name": "resource-id", "Values": [vpc_id]},
                    {"Name": "transit-gateway-id", "Values": [tgw_id]},
                    {"Name": "state", "Values": ["available"]},
                ]
            },
        ).get("TransitGatewayAttachments", [])
        route_table_id = next(
            (
                a["Association"]["TransitGatewayRouteTableId"]
                for a in attachments
                if a.get("Association", {}).get("TransitGatewayRouteTableId")
            ),
            None,
        )
        if not route_table_id:
            return "unreadable"
        routes = call(
            "SearchTransitGatewayRoutes",
            {
                "TransitGatewayRouteTableId": route_table_id,
                "Filters": [{"Name": "route-search.supernet-of-match", "Values": ["52.94.0.1/32"]}],
            },
        ).get("Routes", [])
    except Exception:  # noqa: BLE001 - unreadable is a defined outcome, decided by the probe
        return "unreadable"
    if not routes:
        return "none"
    best = max(routes, key=lambda r: ipaddress.ip_network(r["DestinationCidrBlock"]).prefixlen)
    return "blackhole" if best.get("State") == "blackhole" else "active"


# --------------------------------------------------------------------------------------
# Evaluating
# --------------------------------------------------------------------------------------


def evaluate(inputs: NetworkInputs, facts: NetworkFacts) -> Report:
    """Every check. Never raises for a bad network."""
    report = Report()
    if facts.vpc is None:
        report.add(
            FAIL,
            "vpc",
            inputs.vpc_id,
            f"VPC {inputs.vpc_id} does not exist in this account and region ({inputs.region}).",
            "Check network.existing_vpc.vpc_id, the account and aws_region.",
        )
        return report

    report.vpc_cidrs = [
        a["CidrBlock"]
        for a in facts.vpc.get("CidrBlockAssociationSet", [])
        if a.get("CidrBlockState", {}).get("State", "associated") == "associated"
    ] or [facts.vpc.get("CidrBlock", "")]
    subnets = {s["SubnetId"]: s for s in facts.subnets}

    _check_dns(inputs, facts, report)
    private = _resolve_subnets(inputs.private_subnet_ids, "private", subnets, facts, report)
    model = _resolve_subnets(inputs.model_subnet_ids, "model", subnets, facts, report)
    report.private = private
    report.model = model

    if private:
        _check_distinct_azs(private, "private", report)
        for entry in private:
            _check_egress(entry, facts, report)
            _check_nacl(entry, facts, report)
    if inputs.models_use_private_subnets:
        _check_shared_model_subnets(private, report)
    elif model:
        _check_distinct_azs(model, "model", report)
        _check_model_subnets(model, private, facts, inputs, report)
    elif private and len(private) == len(inputs.private_subnet_ids):
        report.model_cidrs = _allocate_model_cidrs(inputs, report.vpc_cidrs, private, facts, report)

    if private:
        _check_endpoints(inputs, private, facts, report)
    return report


def _check_dns(inputs: NetworkInputs, facts: NetworkFacts, report: Report) -> None:
    interface = [
        e
        for e in inputs.endpoints
        if ENDPOINT_SERVICE_NAMES.get(e, ("", ""))[1] == "Interface"
        or e in EXTRA_ENDPOINT_SERVICE_NAMES
    ]
    if not facts.dns_support:
        if facts.custom_dns:
            report.add(
                WARN,
                "dns",
                inputs.vpc_id,
                "enableDnsSupport is off and the VPC's DHCP options use custom DNS servers; "
                "Lambda resolves AWS endpoints through them.",
                "Make sure those DNS servers resolve public AWS endpoint names.",
            )
        else:
            report.add(
                FAIL,
                "dns",
                inputs.vpc_id,
                "enableDnsSupport is off, so nothing in the VPC can resolve AWS endpoint names.",
                f"aws ec2 modify-vpc-attribute --vpc-id {inputs.vpc_id} --enable-dns-support",
            )
    if interface and not (facts.dns_support and facts.dns_hostnames):
        report.add(
            FAIL,
            "dns",
            inputs.vpc_id,
            f"Interface endpoints with private DNS ({', '.join(interface)}) need both "
            "enableDnsSupport and enableDnsHostnames on the VPC.",
            "Turn both on, or set those services to false in network.endpoints.",
        )


def effective_route_table(subnet_id: str, facts: NetworkFacts) -> dict[str, Any] | None:
    """The subnet's explicitly associated route table, else the VPC main route table."""
    main = None
    for rt in facts.route_tables:
        for assoc in rt.get("Associations", []):
            if assoc.get("SubnetId") == subnet_id:
                return rt
            if assoc.get("Main"):
                main = rt
    return main


def _resolve_subnets(
    ids: list[str],
    role: str,
    subnets: dict[str, dict[str, Any]],
    facts: NetworkFacts,
    report: Report,
) -> list[dict[str, str]]:
    resolved = []
    for subnet_id in ids:
        subnet = subnets.get(subnet_id)
        if subnet is None:
            report.add(
                FAIL,
                "subnet",
                subnet_id,
                f"{role} subnet {subnet_id} is not in VPC {facts.vpc['VpcId']}.",
                "Use a subnet id from this VPC (make network-discover lists them).",
            )
            continue
        if subnet.get("Ipv6Native") or not subnet.get("CidrBlock"):
            report.add(
                FAIL,
                "subnet",
                subnet_id,
                f"{role} subnet {subnet_id} has no IPv4 CIDR; Media Lake needs IPv4 subnets.",
                "Choose a subnet with an IPv4 CIDR.",
            )
            continue
        rt = effective_route_table(subnet_id, facts)
        if rt is None:
            report.add(
                FAIL,
                "subnet",
                subnet_id,
                f"{role} subnet {subnet_id} has no route table and the VPC has no main one.",
                "Associate a route table with the subnet.",
            )
            continue
        resolved.append(
            {
                "subnet_id": subnet_id,
                "az": subnet["AvailabilityZone"],
                "route_table_id": rt["RouteTableId"],
                "cidr": subnet["CidrBlock"],
            }
        )
    return resolved


def _check_distinct_azs(entries: list[dict[str, str]], role: str, report: Report) -> None:
    seen: dict[str, str] = {}
    for entry in entries:
        if entry["az"] in seen:
            report.add(
                FAIL,
                "subnet-az",
                entry["subnet_id"],
                f"{role} subnets {seen[entry['az']]} and {entry['subnet_id']} are both in "
                f"{entry['az']}; each must be in a different availability zone.",
                "Pick one subnet per availability zone.",
            )
        seen.setdefault(entry["az"], entry["subnet_id"])


# ---- egress -------------------------------------------------------------------


def _route_for(address: str, routes: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """Longest-prefix match among a route table's IPv4 CIDR routes."""
    ip = ipaddress.ip_address(address)
    best, best_len = None, -1
    for route in routes:
        cidr = route.get("DestinationCidrBlock")
        if not cidr:
            continue
        net = ipaddress.ip_network(cidr, strict=False)
        if ip in net and net.prefixlen > best_len:
            best, best_len = route, net.prefixlen
    return best


#: Public name for ``make network-discover``, which groups subnets by this route.
route_for = _route_for


def classify_route(route: dict[str, Any] | None, facts: NetworkFacts) -> tuple[str, str, str]:
    """``(level, target, reason)`` for internet traffic sent along ``route``."""
    if route is None:
        return FAIL, "none", "no route covers public IPv4 addresses"
    if route.get("State") == "blackhole":
        return FAIL, _target(route), "the route's target no longer exists (state blackhole)"
    if route.get("GatewayId") == "local":
        return FAIL, "local", "public IPv4 traffic matches the VPC's local route"
    if nat_id := route.get("NatGatewayId"):
        nat = next((n for n in facts.nat_gateways if n.get("NatGatewayId") == nat_id), None)
        if nat is None or nat.get("State") != "available":
            state = nat.get("State") if nat else "not found"
            return FAIL, nat_id, f"NAT gateway {nat_id} is {state}"
        if nat.get("ConnectivityType") == "private":
            return (
                WARN,
                nat_id,
                f"{nat_id} is a private NAT gateway; internet access depends on where its "
                "subnet routes",
            )
        nat_rt = effective_route_table(nat.get("SubnetId", ""), facts)
        nat_route = _route_for("52.94.0.1", nat_rt.get("Routes", []) if nat_rt else [])
        if nat_route and str(nat_route.get("GatewayId", "")).startswith("igw-"):
            return PASS, nat_id, f"NAT gateway {nat_id}"
        return (
            FAIL,
            nat_id,
            f"NAT gateway {nat_id} sits in a subnet with no internet gateway route, so it "
            "cannot reach the internet",
        )
    if tgw_id := route.get("TransitGatewayId"):
        state = facts.tgw_routes.get(tgw_id, "unreadable")
        if state == "active":
            return PASS, tgw_id, f"Transit Gateway {tgw_id} (its route table routes public IPv4)"
        if state in ("blackhole", "none"):
            return (
                FAIL,
                tgw_id,
                f"Transit Gateway {tgw_id}: the route table for this VPC's attachment has "
                + ("a blackhole route" if state == "blackhole" else "no route")
                + " for public IPv4",
            )
        return (
            WARN,
            tgw_id,
            f"Transit Gateway {tgw_id}: its route table cannot be read from this account",
        )
    if core := route.get("CoreNetworkArn"):
        return WARN, core, "Cloud WAN core network; its routing policy is not visible here"
    gateway = str(route.get("GatewayId", ""))
    if gateway.startswith("vpce-"):
        return PASS, gateway, f"firewall or Gateway Load Balancer endpoint {gateway}"
    if gateway.startswith("igw-"):
        return (
            FAIL,
            gateway,
            f"the subnet routes to internet gateway {gateway}, so it is public; Lambda and "
            "Batch network interfaces get no public IP and cannot use it",
        )
    if gateway.startswith("vgw-"):
        return WARN, gateway, f"virtual private gateway {gateway} (on-premises breakout)"
    if pcx := route.get("VpcPeeringConnectionId"):
        return (
            FAIL,
            pcx,
            f"VPC peering connection {pcx}; peering does not carry traffic on to the internet",
        )
    if eni := route.get("NetworkInterfaceId") or route.get("InstanceId"):
        return WARN, eni, f"network appliance or NAT instance {eni}"
    if lgw := route.get("LocalGatewayId"):
        return WARN, lgw, f"Outposts local gateway {lgw}"
    if cgw := route.get("CarrierGatewayId"):
        return FAIL, cgw, f"carrier gateway {cgw} (Wavelength) does not serve Lambda"
    return WARN, _target(route), "unrecognized route target"


def _target(route: dict[str, Any]) -> str:
    for key in (
        "NatGatewayId",
        "TransitGatewayId",
        "GatewayId",
        "VpcPeeringConnectionId",
        "NetworkInterfaceId",
        "InstanceId",
        "CoreNetworkArn",
        "LocalGatewayId",
        "CarrierGatewayId",
    ):
        if route.get(key):
            return str(route[key])
    return "unknown"


def egress_for(subnet_id: str, facts: NetworkFacts) -> tuple[str, list[tuple[str, str, str]]]:
    """Worst egress level for a subnet and the distinct ``(level, target, reason)`` seen."""
    rt = effective_route_table(subnet_id, facts)
    routes = rt.get("Routes", []) if rt else []
    seen: dict[str, tuple[str, str, str]] = {}
    for probe in PUBLIC_PROBES:
        result = classify_route(_route_for(probe, routes), facts)
        seen.setdefault(result[1] + result[2], result)
    results = list(seen.values())
    worst = max((r[0] for r in results), key=_ORDER.__getitem__)
    return worst, results


def _check_egress(entry: dict[str, str], facts: NetworkFacts, report: Report) -> None:
    worst, results = egress_for(entry["subnet_id"], facts)
    targets = "; ".join(r[2] for r in results)
    if worst == PASS:
        report.add(PASS, "egress", entry["subnet_id"], f"internet egress through {targets}")
    elif worst == WARN:
        report.add(
            WARN,
            "egress",
            entry["subnet_id"],
            f"internet egress cannot be confirmed from route tables: {targets}.",
            "The deploy runs an egress probe in this subnet and fails if it cannot reach AWS "
            "and the internet.",
        )
    else:
        bad = "; ".join(r[2] for r in results if r[0] == FAIL)
        report.add(
            FAIL,
            "egress",
            entry["subnet_id"],
            f"private subnet {entry['subnet_id']} has no working IPv4 internet egress: {bad}.",
            "Route 0.0.0.0/0 from the subnet's route table to a NAT gateway, Transit Gateway, "
            "firewall endpoint or appliance that reaches the internet, or choose another subnet.",
        )


def _nacl_allows(entries: list[dict[str, Any]], egress: bool, port: int, address: str) -> bool:
    ip = ipaddress.ip_address(address)
    for entry in sorted(
        (e for e in entries if e.get("Egress") is egress), key=lambda e: e["RuleNumber"]
    ):
        cidr = entry.get("CidrBlock")
        if not cidr or ip not in ipaddress.ip_network(cidr, strict=False):
            continue
        protocol = str(entry.get("Protocol"))
        if protocol not in ("-1", "6"):
            continue
        if protocol == "6":
            ports = entry.get("PortRange") or {}
            if not ports.get("From", 0) <= port <= ports.get("To", 65535):
                continue
        return entry.get("RuleAction") == "allow"
    return False


def _check_nacl(entry: dict[str, str], facts: NetworkFacts, report: Report) -> None:
    subnet_id = entry["subnet_id"]
    acl = next(
        (
            a
            for a in facts.network_acls
            if any(x.get("SubnetId") == subnet_id for x in a.get("Associations", []))
        ),
        None,
    ) or next((a for a in facts.network_acls if a.get("IsDefault")), None)
    if acl is None:
        return
    rules = acl.get("Entries", [])
    problems = []
    if not _nacl_allows(rules, True, _HTTPS, "52.94.0.1"):
        problems.append("outbound TCP 443")
    for port in _EPHEMERAL:
        if not _nacl_allows(rules, False, port, "52.94.0.1"):
            problems.append("inbound TCP 1024-65535 (return traffic)")
            break
    if problems:
        report.add(
            FAIL,
            "network-acl",
            subnet_id,
            f"network ACL {acl.get('NetworkAclId')} on {subnet_id} denies "
            + " and ".join(problems)
            + " to public addresses.",
            "Allow those in the ACL, or choose a subnet whose ACL does.",
        )


# ---- model subnets and endpoints -----------------------------------------------------


def _gateway_endpoints_on(
    route_table_id: str, facts: NetworkFacts, inputs: NetworkInputs
) -> list[dict[str, Any]]:
    return [
        e
        for e in facts.vpc_endpoints
        if e.get("VpcEndpointType") == "Gateway"
        and not inputs.owns(e)
        and e.get("State", "available").lower() not in ("deleted", "deleting", "failed")
        and route_table_id in e.get("RouteTableIds", [])
    ]


def _check_model_subnets(
    model: list[dict[str, str]],
    private: list[dict[str, str]],
    facts: NetworkFacts,
    inputs: NetworkInputs,
    report: Report,
) -> None:
    private_azs = {p["az"] for p in private}
    model_azs = {m["az"] for m in model}
    if private and model_azs != private_azs:
        report.add(
            FAIL,
            "model-subnet",
            ",".join(m["subnet_id"] for m in model),
            f"model subnets are in {sorted(model_azs)} but the private subnets are in "
            f"{sorted(private_azs)}; there must be one model subnet in each private-subnet AZ.",
            "Pick model subnets in the same availability zones as the private subnets.",
        )
    private_rts = {p["route_table_id"]: p["subnet_id"] for p in private}
    for entry in model:
        rt_id = entry["route_table_id"]
        rt = next((r for r in facts.route_tables if r["RouteTableId"] == rt_id), {})
        problems = []
        if rt_id in private_rts:
            problems.append(f"shares route table {rt_id} with private subnet {private_rts[rt_id]}")
        for route in rt.get("Routes", []):
            dest = route.get("DestinationCidrBlock") or route.get("DestinationIpv6CidrBlock")
            if dest in ("0.0.0.0/0", "::/0"):
                problems.append(f"has a default route ({dest} -> {_target(route)})")
        for endpoint in _gateway_endpoints_on(rt_id, facts, inputs):
            problems.append(
                f"has gateway endpoint {endpoint.get('VpcEndpointId')} on its route table"
            )
        if problems:
            report.add(
                FAIL,
                "model-subnet",
                entry["subnet_id"],
                f"model subnet {entry['subnet_id']} is not isolated: " + "; ".join(problems) + ".",
                "Model subnets need their own route table with only the local route. Fix it, "
                "or leave model_subnet_ids empty so Media Lake creates them.",
            )
        else:
            report.add(PASS, "model-subnet", entry["subnet_id"], "isolated")


def _too_small(entry: dict[str, str], report: Report) -> bool:
    """FAIL (and True) when a private subnet is too small to also host models."""
    prefix = ipaddress.ip_network(entry["cidr"]).prefixlen
    if prefix <= SHARED_SUBNET_SMALLEST_MASK:
        return False
    report.add(
        FAIL,
        "model-subnet",
        entry["subnet_id"],
        f"private subnet {entry['subnet_id']} ({entry['cidr']}) is too small to also host "
        f"runtime models; it must be /{SHARED_SUBNET_SMALLEST_MASK} or larger.",
        f"Choose a /{SHARED_SUBNET_SMALLEST_MASK} or larger private subnet, or turn "
        "models_use_private_subnets off.",
    )
    return True


def _check_shared_model_subnets(private: list[dict[str, str]], report: Report) -> None:
    """``models_use_private_subnets``: models share the private subnets.

    Nothing is isolated, so the only checks are size, and a warning that the models
    lose their restricted S3 gateway endpoint and run beside the private route.
    """
    for entry in private:
        if not _too_small(entry, report):
            report.add(PASS, "model-subnet", entry["subnet_id"], "shared with runtime models")
    if private:
        report.add(
            WARN,
            "model-subnet",
            ",".join(e["subnet_id"] for e in private),
            "models_use_private_subnets is on: runtime models run in the private subnets, "
            "with no restricted model S3 endpoint. They reach S3 the way the private "
            "subnets do (their gateway endpoint, or internet egress), limited by the model "
            "security group (HTTPS to S3 only) and the model roles.",
        )


def _check_endpoints(
    inputs: NetworkInputs, private: list[dict[str, str]], facts: NetworkFacts, report: Report
) -> None:
    private_rts = {p["route_table_id"] for p in private}
    live = [
        e
        for e in facts.vpc_endpoints
        if e.get("State", "available").lower() not in ("deleted", "deleting", "failed", "rejected")
        and not inputs.owns(e)
    ]
    for key, (suffix, kind) in ENDPOINT_SERVICE_NAMES.items():
        service = f"com.amazonaws.{inputs.region}.{suffix}"
        same = [e for e in live if e.get("ServiceName") == service]
        wanted = key in inputs.endpoints
        if kind == "Gateway":
            clash = [e for e in same if private_rts & set(e.get("RouteTableIds", []))]
        else:
            clash = [e for e in same if e.get("PrivateDnsEnabled")]
        if wanted and clash:
            ids = ", ".join(e.get("VpcEndpointId", "?") for e in clash)
            report.add(
                FAIL,
                "endpoint",
                key,
                f"the VPC already has a {service} {kind.lower()} endpoint ({ids})"
                + (
                    " on the private subnets' route tables"
                    if kind == "Gateway"
                    else " with private DNS"
                )
                + "; Media Lake cannot create a second one.",
                f"Set network.endpoints.{key}: false to use the existing endpoint.",
            )
        elif not wanted:
            # Media Lake uses the customer's endpoint for this service: a gateway endpoint
            # on the private route tables, or an interface endpoint whose private DNS
            # answers the service name. Anything else is not on Media Lake's path.
            used = clash
            if not used:
                report.add(
                    WARN,
                    "endpoint",
                    key,
                    f"no {service} endpoint "
                    + (
                        "is on the private subnets' route tables"
                        if kind == "Gateway"
                        else "with private DNS exists"
                    )
                    + " and Media Lake will not create one; that traffic uses the private "
                    "subnets' internet egress.",
                )
                continue
            for endpoint in used:
                _check_customer_endpoint(key, service, kind, endpoint, private, facts, report)

    # Additional endpoints are off by default, so one that is not asked for is not a
    # finding. One that is asked for must not meet an endpoint that already answers the
    # service's private DNS name in this VPC.
    for key, suffix in EXTRA_ENDPOINT_SERVICE_NAMES.items():
        if key not in inputs.endpoints:
            continue
        service = f"com.amazonaws.{inputs.region}.{suffix}"
        clash = [e for e in live if e.get("ServiceName") == service and e.get("PrivateDnsEnabled")]
        if clash:
            ids = ", ".join(e.get("VpcEndpointId", "?") for e in clash)
            report.add(
                FAIL,
                "endpoint",
                key,
                f"the VPC already has a {service} interface endpoint ({ids}) with private "
                "DNS; Media Lake cannot create a second one.",
                f"Set network.endpoints.{key}: false to use the existing endpoint.",
            )


def endpoint_attribute(key: str) -> str:
    """The custom-resource attribute that carries the subnets of endpoint ``key``.

    Same rule as ``constants.VpcEndpoints.attribute`` (a test checks it).
    """
    return "".join(part.capitalize() for part in key.split("_"))


def endpoint_subnets(
    services: dict[str, str],
    subnets: list[dict[str, Any]],
    offered: list[dict[str, Any]],
) -> tuple[dict[str, list[str]], list[str]]:
    """Which of ``subnets`` each interface endpoint can be placed in.

    An endpoint service is not offered in every availability zone of a Region, and an
    endpoint created with a subnet in a zone its service does not serve fails. Zone
    names are per-account aliases, so this cannot be decided before the deploy.

    ``services`` maps a config key to its endpoint service name, ``subnets`` is the
    ``Subnets`` of ``DescribeSubnets`` for the private subnets, and ``offered`` is the
    ``ServiceDetails`` of ``DescribeVpcEndpointServices``. Returns the subnet ids per
    key, in the order of ``subnets``, and one problem line per key that has none.
    """
    zones = {
        d.get("ServiceName"): set(d.get("AvailabilityZones", []))
        for d in offered
        if any(t.get("ServiceType") == "Interface" for t in d.get("ServiceType", []))
    }
    placed: dict[str, list[str]] = {}
    problems: list[str] = []
    for key, service in services.items():
        if service not in zones:
            problems.append(
                f"- {key}: this Region does not offer the endpoint service {service}. "
                f"Set network.endpoints.{key}: false."
            )
            continue
        usable = [s["SubnetId"] for s in subnets if s.get("AvailabilityZone") in zones[service]]
        if not usable:
            problems.append(
                f"- {key}: {service} is not offered in the availability zones of the private "
                f"subnets ({', '.join(sorted({s.get('AvailabilityZone', '?') for s in subnets}))}). "
                f"Set network.endpoints.{key}: false."
            )
            continue
        placed[key] = usable
    return placed, problems


#: The policy AWS gives an endpoint created without one: full access.
_FULL_ACCESS = {"Effect": "Allow", "Principal": "*", "Action": "*", "Resource": "*"}


def _is_full_access(document: Any) -> bool:
    """True for the default endpoint policy (or none), which allows everything."""
    if not document:
        return True
    try:
        policy = json.loads(document) if isinstance(document, str) else document
    except ValueError:
        return False
    statements = policy.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]

    def norm(value: Any) -> Any:
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if isinstance(value, dict) and set(value) == {"AWS"}:
            return norm(value["AWS"])
        return value

    return any(
        "Condition" not in st and all(norm(st.get(k)) == v for k, v in _FULL_ACCESS.items())
        for st in statements
    )


def _allows_443_from(group: dict[str, Any], cidr: str) -> str:
    """``"yes"``, ``"unknown"`` (only a prefix-list rule could allow it) or ``"no"``."""
    net = ipaddress.ip_network(cidr)
    unknown = False
    for perm in group.get("IpPermissions", []):
        protocol = str(perm.get("IpProtocol"))
        if protocol not in ("-1", "tcp", "6"):
            continue
        if protocol != "-1" and not perm.get("FromPort", 0) <= _HTTPS <= perm.get("ToPort", 65535):
            continue
        for r in perm.get("IpRanges", []):
            if net.subnet_of(ipaddress.ip_network(r["CidrIp"], strict=False)):
                return "yes"
        if perm.get("PrefixListIds"):
            unknown = True
        # A rule naming another security group never covers Media Lake's, which the
        # deploy creates new.
    return "unknown" if unknown else "no"


def _check_customer_endpoint(
    key: str,
    service: str,
    kind: str,
    endpoint: dict[str, Any],
    private: list[dict[str, str]],
    facts: NetworkFacts,
    report: Report,
) -> None:
    """The customer's endpoint Media Lake will use must let Media Lake through."""
    endpoint_id = endpoint.get("VpcEndpointId", "?")
    if kind == "Interface":
        groups = [
            facts.security_groups.get(g.get("GroupId"), {}) for g in endpoint.get("Groups", [])
        ]
        blocked, unconfirmed = [], []
        for entry in private:
            verdicts = {_allows_443_from(g, entry["cidr"]) for g in groups if g}
            if "yes" in verdicts:
                continue
            (unconfirmed if "unknown" in verdicts else blocked).append(entry)
        if blocked:
            report.add(
                FAIL,
                "endpoint",
                key,
                f"the VPC's {service} endpoint {endpoint_id}, which Media Lake will use, does not "
                "allow HTTPS from private subnet(s) "
                + ", ".join(f"{e['subnet_id']} ({e['cidr']})" for e in blocked)
                + "; Media Lake's calls to it would time out.",
                "Allow TCP 443 from those subnet CIDRs (or the VPC CIDR) in the endpoint's security "
                f"group, or set network.endpoints.{key}: true and remove or disable private DNS on "
                "the existing endpoint.",
            )
        elif unconfirmed:
            report.add(
                WARN,
                "endpoint",
                key,
                f"the VPC's {service} endpoint {endpoint_id} allows HTTPS only through prefix-list "
                "rules, which cannot be checked here, for "
                + ", ".join(e["subnet_id"] for e in unconfirmed)
                + ".",
                "Make sure the prefix lists include the private subnet CIDRs.",
            )
        else:
            report.add(PASS, "endpoint", key, f"uses the VPC's {service} endpoint {endpoint_id}")
    if not _is_full_access(endpoint.get("PolicyDocument")):
        report.add(
            WARN,
            "endpoint",
            key,
            f"the VPC's {service} {kind.lower()} endpoint {endpoint_id}, which Media Lake will use, "
            "has a custom endpoint policy; calls it does not allow fail at runtime.",
            "Make sure the policy allows Media Lake's resources (its {prefix}-{env}-* buckets, "
            "tables, secrets and event buses), or set network.endpoints."
            f"{key}: true so Media Lake uses its own endpoint"
            + (
                " (after removing the existing one from the private route tables)."
                if kind == "Gateway"
                else " (after disabling private DNS on the existing one)."
            ),
        )


# ---- model subnet CIDRs -------------------------------------------------------


def _allocate_model_cidrs(
    inputs: NetworkInputs,
    vpc_cidrs: list[str],
    private: list[dict[str, str]],
    facts: NetworkFacts,
    report: Report,
) -> list[str]:
    """One CIDR per private-subnet AZ for the model subnets Media Lake creates.

    Model subnets this deployment created on an earlier run (its owner tags plus
    :data:`MODEL_SUBNET_TAG`) keep their CIDR, so an update never
    moves them. Otherwise explicit ``model_subnet_cidrs`` are checked, or the lowest free
    blocks of ``model_subnet_mask`` are taken from the VPC's CIDRs, in AZ order.
    """
    vpc_nets = [ipaddress.ip_network(c) for c in vpc_cidrs if c]
    own: dict[str, str] = {}
    taken: list[ipaddress.IPv4Network] = []
    for subnet in facts.subnets:
        if not subnet.get("CidrBlock"):
            continue
        tags = {t.get("Key"): t.get("Value") for t in subnet.get("Tags", [])}
        if inputs.owns(subnet) and MODEL_SUBNET_TAG in tags:
            own[subnet["AvailabilityZone"]] = subnet["CidrBlock"]
        else:
            taken.append(ipaddress.ip_network(subnet["CidrBlock"]))

    if inputs.model_subnet_cidrs:
        chosen = []
        for entry, raw in zip(private, inputs.model_subnet_cidrs, strict=False):
            net = ipaddress.ip_network(raw)
            if own.get(entry["az"]) == raw:
                chosen.append(raw)
                continue
            if not any(net.subnet_of(v) for v in vpc_nets if v.version == net.version):
                report.add(
                    FAIL,
                    "model-cidr",
                    raw,
                    f"model subnet CIDR {raw} is outside the VPC's CIDRs ({', '.join(vpc_cidrs)}).",
                    "Use a block inside the VPC CIDR, or add a secondary CIDR to the VPC.",
                )
                continue
            clash = next((t for t in taken if t.overlaps(net)), None)
            if clash is not None:
                report.add(
                    FAIL,
                    "model-cidr",
                    raw,
                    f"model subnet CIDR {raw} overlaps existing subnet {clash}.",
                    "Choose a free block (make network-discover shows the free space).",
                )
                continue
            chosen.append(raw)
        if len(chosen) == len(private):
            report.add(PASS, "model-cidr", ",".join(chosen), "model subnet CIDRs are free")
        return chosen if len(chosen) == len(private) else []

    chosen_nets: list[ipaddress.IPv4Network] = []
    chosen: list[str] = []
    for entry in private:
        if entry["az"] in own:
            net = ipaddress.ip_network(own[entry["az"]])
        else:
            net = _lowest_free(vpc_nets, taken + chosen_nets, inputs.model_subnet_mask)
            if net is None:
                report.add(
                    FAIL,
                    "model-cidr",
                    inputs.vpc_id,
                    f"not enough free address space in {', '.join(vpc_cidrs)} for "
                    f"{len(private)} model subnets of /{inputs.model_subnet_mask}.",
                    "Set network.existing_vpc.model_subnet_cidrs, a smaller model_subnet_mask "
                    "(up to 28), add a secondary CIDR to the VPC, "
                    "supply model_subnet_ids, or set models_use_private_subnets: true.",
                )
                return []
        chosen_nets.append(net)
        chosen.append(str(net))
    report.add(PASS, "model-cidr", ",".join(chosen), "model subnets will use these CIDRs")
    return chosen


def _lowest_free(
    vpc_nets: list[ipaddress.IPv4Network], taken: list[ipaddress.IPv4Network], mask: int
) -> ipaddress.IPv4Network | None:
    for vpc_net in vpc_nets:
        if vpc_net.version != 4 or vpc_net.prefixlen > mask:
            continue
        for candidate in vpc_net.subnets(new_prefix=mask):
            if not any(candidate.overlaps(t) for t in taken):
                return candidate
    return None


def free_blocks(vpc_cidrs: list[str], subnet_cidrs: list[str], mask: int) -> int:
    """How many free blocks of ``mask`` the VPC has (for ``make network-discover``)."""
    taken = [ipaddress.ip_network(c) for c in subnet_cidrs]
    count = 0
    for cidr in vpc_cidrs:
        net = ipaddress.ip_network(cidr)
        if net.version != 4 or net.prefixlen > mask:
            continue
        count += sum(
            1 for c in net.subnets(new_prefix=mask) if not any(c.overlaps(t) for t in taken)
        )
    return count

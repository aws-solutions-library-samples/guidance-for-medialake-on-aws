#!/usr/bin/env python3
"""Find the ids for ``network.existing_vpc`` (``make network-discover``).

Existing-VPC design. Read-only AWS CLI calls.

Without ``--vpc`` it lists the region's VPCs. With ``--vpc`` it lists that VPC's subnets
grouped by what their route table allows (private with egress, isolated, public), the
VPC's endpoints and the free address space for model subnets, then prints a suggested
``network`` block to copy into deploy-config.yaml and check with ``make validate-config``.

Exit codes: 0 listed, 2 usage or credentials error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _awscli import AwsCli, AwsCliError, AwsCliMissing, import_infra  # noqa: E402

import_infra()
from custom_resources.network_lookup import checks  # noqa: E402

PRIVATE, ISOLATED, PUBLIC = "private", "isolated", "public"
MAX_SUBNETS = 3


def _name(resource: dict[str, Any]) -> str:
    return next((t["Value"] for t in resource.get("Tags", []) if t.get("Key") == "Name"), "")


def list_vpcs(aws: AwsCli) -> list[dict[str, Any]]:
    vpcs = aws.run("ec2", "DescribeVpcs").get("Vpcs", [])
    subnets = aws.run("ec2", "DescribeSubnets").get("Subnets", [])
    rows = []
    for vpc in vpcs:
        vpc_id = vpc["VpcId"]

        def attr(name: str, vpc_id: str = vpc_id) -> bool:
            key = name[0].upper() + name[1:]
            resp = aws.run("ec2", "DescribeVpcAttribute", {"VpcId": vpc_id, "Attribute": name})
            return bool(resp.get(key, {}).get("Value"))

        rows.append(
            {
                "vpc_id": vpc_id,
                "name": _name(vpc),
                "cidrs": [
                    a["CidrBlock"]
                    for a in vpc.get("CidrBlockAssociationSet", [])
                    if a.get("CidrBlockState", {}).get("State") == "associated"
                ]
                or [vpc.get("CidrBlock", "")],
                "default": bool(vpc.get("IsDefault")),
                "dns_support": attr("enableDnsSupport"),
                "dns_hostnames": attr("enableDnsHostnames"),
                "subnets": sum(1 for s in subnets if s.get("VpcId") == vpc_id),
            }
        )
    return rows


def classify(facts: checks.NetworkFacts) -> list[dict[str, Any]]:
    """Each subnet with its kind (private / isolated / public) and egress verdict."""
    rows = []
    for subnet in facts.subnets:
        subnet_id = subnet["SubnetId"]
        rt = checks.effective_route_table(subnet_id, facts) or {}
        routes = rt.get("Routes", [])
        route = checks.route_for("52.94.0.1", routes)
        if route is None or route.get("GatewayId") == "local":
            kind, level, reason = ISOLATED, "", "no route to the internet"
        elif str(route.get("GatewayId", "")).startswith("igw-"):
            kind, level, reason = PUBLIC, "", f"internet gateway {route['GatewayId']}"
        else:
            level, results = checks.egress_for(subnet_id, facts)
            kind, reason = PRIVATE, "; ".join(r[2] for r in results)
        gateway = [
            e["ServiceName"].rsplit(".", 1)[-1]
            for e in facts.vpc_endpoints
            if e.get("VpcEndpointType") == "Gateway"
            and rt.get("RouteTableId") in e.get("RouteTableIds", [])
        ]
        rows.append(
            {
                "subnet_id": subnet_id,
                "name": _name(subnet),
                "az": subnet.get("AvailabilityZone", ""),
                "cidr": subnet.get("CidrBlock") or "(IPv6 only)",
                "free_ips": subnet.get("AvailableIpAddressCount", 0),
                "route_table_id": rt.get("RouteTableId", ""),
                "kind": kind,
                "egress": level,
                "egress_via": reason,
                "gateway_endpoints": gateway,
                "ipv4": bool(subnet.get("CidrBlock")),
            }
        )
    order = {PRIVATE: 0, ISOLATED: 1, PUBLIC: 2}
    rows.sort(key=lambda r: (order[r["kind"]], r["az"], r["subnet_id"]))
    return rows


def suggest(
    region: str, vpc_id: str, facts: checks.NetworkFacts, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """A ``network`` block for deploy-config.yaml, or the reason there is none."""
    private: dict[str, dict[str, Any]] = {}
    rank = {checks.PASS: 0, checks.WARN: 1}
    for row in rows:
        if row["kind"] != PRIVATE or row["egress"] not in rank or not row["ipv4"]:
            continue
        best = private.get(row["az"])
        if best is None or (rank[row["egress"]], -row["free_ips"]) < (
            rank[best["egress"]],
            -best["free_ips"],
        ):
            private[row["az"]] = row
    chosen = sorted(private.values(), key=lambda r: r["az"])[:MAX_SUBNETS]
    if len(chosen) < 2:
        return {
            "reason": f"{len(chosen)} private subnet(s) with egress in distinct AZs; Media Lake "
            "needs 2 or 3."
        }
    private_ids = [r["subnet_id"] for r in chosen]

    # Isolated subnets in the same AZs, kept only if they pass the model-subnet checks.
    model_ids: list[str] = []
    isolated = {r["az"]: r["subnet_id"] for r in rows if r["kind"] == ISOLATED and r["ipv4"]}
    candidate = [isolated.get(r["az"]) for r in chosen]
    if all(candidate):
        probe = checks.evaluate(
            checks.NetworkInputs(
                region=region,
                vpc_id=vpc_id,
                private_subnet_ids=private_ids,
                model_subnet_ids=[c for c in candidate if c],
            ),
            facts,
        )
        if not [f for f in probe.failed if f.check in ("model-subnet", "subnet-az")]:
            model_ids = [c for c in candidate if c]

    all_endpoints = list(checks.ENDPOINT_SERVICE_NAMES)
    report = checks.evaluate(
        checks.NetworkInputs(
            region=region,
            vpc_id=vpc_id,
            private_subnet_ids=private_ids,
            model_subnet_ids=model_ids,
            endpoints=all_endpoints,
        ),
        facts,
    )
    clashes = sorted({f.subject for f in report.failed if f.check == "endpoint"})
    existing: dict[str, Any] = {"vpc_id": vpc_id, "private_subnet_ids": private_ids}
    if model_ids:
        existing["model_subnet_ids"] = model_ids
    block: dict[str, Any] = {"existing_vpc": existing}
    block["endpoints"] = dict.fromkeys(clashes, False) if clashes else True
    other = [f for f in report.failed if f.check != "endpoint"]
    if clashes:
        # With those services skipped, Media Lake uses the VPC's own endpoints for them:
        # report what would stop it (security group) or might (custom policy).
        skipped = checks.evaluate(
            checks.NetworkInputs(
                region=region,
                vpc_id=vpc_id,
                private_subnet_ids=private_ids,
                model_subnet_ids=model_ids,
                endpoints=[e for e in all_endpoints if e not in clashes],
            ),
            facts,
        )
        other += [
            f
            for f in skipped.findings
            if f.check == "endpoint" and f.subject in clashes and f.level != checks.PASS
        ]
    return {"network": block, "problems": [f.as_dict() for f in other]}


def render_yaml(block: dict[str, Any]) -> str:
    net = block["network"]
    existing = net["existing_vpc"]
    lines = [
        "    network:",
        "      existing_vpc:",
        f"        vpc_id: {existing['vpc_id']}",
        "        private_subnet_ids: [" + ", ".join(existing["private_subnet_ids"]) + "]",
    ]
    if existing.get("model_subnet_ids"):
        lines.append("        model_subnet_ids: [" + ", ".join(existing["model_subnet_ids"]) + "]")
    else:
        lines.append(
            "        # model_subnet_ids omitted: Media Lake creates isolated model subnets"
        )
        lines.append(
            "        # (no room for them? models_use_private_subnets: true runs models in the"
        )
        lines.append("        # private subnets, each /26 or larger)")
    if net["endpoints"] is True:
        lines.append("      endpoints: true")
    else:
        lines.append("      endpoints:   # the VPC already has these; Media Lake uses them")
        lines += [f"        {key}: false" for key in net["endpoints"]]
    return "\n".join(lines)


def print_vpcs(rows: list[dict[str, Any]], region: str) -> None:
    print(f"VPCs in {region}:\n")
    print(f"  {'VPC':<23} {'Name':<28} {'CIDR':<30} {'DNS':<9} Subnets")
    for r in rows:
        dns = (
            "on"
            if r["dns_support"] and r["dns_hostnames"]
            else ("support" if r["dns_support"] else "off")
        )
        name = (r["name"] + (" (default)" if r["default"] else ""))[:28]
        print(
            f"  {r['vpc_id']:<23} {name:<28} {','.join(r['cidrs'])[:30]:<30} {dns:<9} {r['subnets']}"
        )
    print("\nNext: make network-discover VPC=<vpc-id>")


def print_vpc(
    vpc_id: str,
    facts: checks.NetworkFacts,
    rows: list[dict[str, Any]],
    suggestion: dict[str, Any],
) -> None:
    cidrs = [
        a["CidrBlock"]
        for a in facts.vpc.get("CidrBlockAssociationSet", [])
        if a.get("CidrBlockState", {}).get("State") == "associated"
    ] or [facts.vpc.get("CidrBlock", "")]
    print(f"VPC {vpc_id} {_name(facts.vpc)}  {', '.join(cidrs)}")
    print(
        f"  DNS support {'on' if facts.dns_support else 'off'}, "
        f"DNS hostnames {'on' if facts.dns_hostnames else 'off'}"
    )
    titles = {
        PRIVATE: "Private subnets (internet egress, not public)",
        ISOLATED: "Isolated subnets (no internet route; model subnet candidates)",
        PUBLIC: "Public subnets (internet gateway; not usable for Media Lake)",
    }
    for kind in (PRIVATE, ISOLATED, PUBLIC):
        group = [r for r in rows if r["kind"] == kind]
        if not group:
            continue
        print(f"\n{titles[kind]}:")
        for r in group:
            verdict = {checks.PASS: "ok", checks.WARN: "unconfirmed", checks.FAIL: "BROKEN"}.get(
                r["egress"], ""
            )
            gw = (
                f" gw-endpoints={','.join(r['gateway_endpoints'])}"
                if r["gateway_endpoints"]
                else ""
            )
            print(
                f"  {r['subnet_id']:<26} {r['az']:<12} {r['cidr']:<18} {r['free_ips']:>5} free  "
                f"{r['route_table_id']:<23} {r['name'][:24]}"
            )
            print(f"      via {r['egress_via']}" + (f" [{verdict}]" if verdict else "") + gw)
    live = [e for e in facts.vpc_endpoints if e.get("State", "").lower() == "available"]
    print("\nVPC endpoints:" + ("" if live else " none"))
    for e in live:
        dns = " private-dns" if e.get("PrivateDnsEnabled") else ""
        print(
            f"  {e['VpcEndpointId']:<24} {e.get('VpcEndpointType', ''):<10} {e['ServiceName']}{dns}"
        )
    subnet_cidrs = [s["CidrBlock"] for s in facts.subnets if s.get("CidrBlock")]
    free24 = checks.free_blocks(cidrs, subnet_cidrs, 24)
    free28 = checks.free_blocks(cidrs, subnet_cidrs, 28)
    print(f"\nFree space for Media Lake-created model subnets: {free24} x /24, {free28} x /28")

    print("\nSuggested deploy-config.yaml block (under your environment):\n")
    if "network" not in suggestion:
        print(f"  none: {suggestion['reason']}")
        return
    print(render_yaml(suggestion))
    for p in suggestion["problems"]:
        print(f"\n  ! {p['subject']}: {p['message']}")
    print("\nThen: make validate-config")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--vpc", default=None, help="VPC id to inspect")
    parser.add_argument("--region", default=None, help="region (default: the CLI's region)")
    parser.add_argument("--profile", default=None, help="AWS CLI profile (default chain if unset)")
    parser.add_argument("--json", action="store_true", help="print raw findings as JSON")
    args = parser.parse_args(argv)

    aws = AwsCli(profile=args.profile)
    try:
        region = args.region or aws.configured_region()
        if not region:
            print(
                "✗ no region: pass REGION=<region> (or configure one for the CLI).", file=sys.stderr
            )
            return 2
        aws = aws.with_region(region)
        identity = aws.run("sts", "GetCallerIdentity")
        if not args.json:
            print(
                f"Account {identity.get('Account')}, caller {identity.get('Arn')}, region {region}"
                + (f", profile {args.profile}" if args.profile else "")
                + "\n"
            )
        if not args.vpc:
            rows = list_vpcs(aws)
            if args.json:
                print(json.dumps({"region": region, "vpcs": rows}, indent=2))
            else:
                print_vpcs(rows, region)
            return 0
        facts = checks.collect(aws.ec2_call(region), args.vpc)
        if facts.vpc is None:
            print(f"✗ VPC {args.vpc} does not exist in {region}.", file=sys.stderr)
            return 2
        rows = classify(facts)
        suggestion = suggest(region, args.vpc, facts, rows)
        if args.json:
            print(
                json.dumps({"region": region, "subnets": rows, "suggestion": suggestion}, indent=2)
            )
        else:
            print_vpc(args.vpc, facts, rows, suggestion)
        return 0
    except AwsCliMissing as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    except AwsCliError as e:
        print(f"✗ {e}. Check the credentials (PROFILE=<name>) and region.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

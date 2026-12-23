"""Deploy-time network lookup and egress probe for an existing VPC.

One Provider-framework handler, two resources in ``CoreStack`` (existing-VPC
design), told apart by ``Action``:

``lookup``
    Reads the customer VPC through EC2 describe calls and runs every check in
    ``checks.py``. Any failure raises, so ``CoreStack`` fails before it creates
    anything in the VPC, with one message listing every problem. Otherwise it
    returns each private (and supplied model) subnet's AZ, route table and CIDR in
    config order, and the CIDRs for Media Lake-created model subnets.

``probe``
    Invokes one probe Lambda per private subnet (each attached to that subnet with
    the Lambda security group) and raises unless every subnet reached both the
    regional STS endpoint and ``checkip.amazonaws.com`` over HTTPS. This decides the
    cases route tables cannot: a Transit Gateway in another account, Cloud WAN, a
    firewall's rules, on-premises breakout.

``endpoint-subnets``
    For the additional interface endpoints (``network.endpoints``, in a created or an
    existing VPC): returns, per endpoint, the private subnets whose availability zone
    its service is offered in, and raises when a service has none.

Delete is a no-op for all three: nothing here creates anything.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import boto3
from botocore.config import Config

try:  # Lambda: the asset root is this directory.
    import checks  # type: ignore[import-not-found]
except ImportError:  # tests and scripts import it as a package.
    from custom_resources.network_lookup import checks  # type: ignore[no-redef]

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_CONFIG = Config(retries={"mode": "adaptive", "max_attempts": 8})
#: CloudFormation keeps about 4 KB of a failure reason.
_MAX_REASON = 3500


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def make_call(client: Any):
    """A ``checks.Call`` over a boto3 EC2 client, paginating where the API does."""

    def call(operation: str, params: dict[str, Any]) -> dict[str, Any]:
        method = _snake(operation)
        if not client.can_paginate(method):
            return getattr(client, method)(**params)
        merged: dict[str, Any] = {}
        for page in client.get_paginator(method).paginate(**params):
            for key, value in page.items():
                if isinstance(value, list):
                    merged.setdefault(key, []).extend(value)
                elif key != "ResponseMetadata":
                    merged.setdefault(key, value)
        return merged

    return call


def _csv(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if str(v)]
    return [v for v in str(value or "").split(",") if v]


def inputs_from(props: dict[str, Any]) -> checks.NetworkInputs:
    return checks.NetworkInputs(
        region=props["Region"],
        vpc_id=props["VpcId"],
        private_subnet_ids=_csv(props.get("PrivateSubnetIds")),
        model_subnet_ids=_csv(props.get("ModelSubnetIds")),
        model_subnet_cidrs=_csv(props.get("ModelSubnetCidrs")),
        model_subnet_mask=int(props.get("ModelSubnetMask", 24)),
        models_use_private_subnets=str(props.get("ModelsUsePrivateSubnets", "false")).lower()
        == "true",
        endpoints=_csv(props.get("Endpoints")),
        resource_prefix=props.get("ResourcePrefix", ""),
        environment=props.get("Environment", ""),
    )


def _failure_text(report: checks.Report) -> str:
    lines = [f"Existing VPC check failed ({len(report.failed)} problem(s)):"]
    for f in report.failed:
        lines.append(f"- {f.subject}: {f.message}" + (f" Fix: {f.fix}" if f.fix else ""))
    text = "\n".join(lines)
    return text if len(text) <= _MAX_REASON else text[: _MAX_REASON - 20] + "\n... (truncated)"


def lookup(props: dict[str, Any], ec2: Any) -> dict[str, Any]:
    inputs = inputs_from(props)
    facts = checks.collect(make_call(ec2), inputs.vpc_id)
    report = checks.evaluate(inputs, facts)
    for finding in report.findings:
        logger.info(json.dumps(finding.as_dict()))
    if not report.ok:
        raise RuntimeError(_failure_text(report))

    data: dict[str, str] = {"VpcCidr": report.vpc_cidrs[0] if report.vpc_cidrs else ""}
    for i, entry in enumerate(report.private):
        data[f"PrivateAz{i}"] = entry["az"]
        data[f"PrivateRouteTable{i}"] = entry["route_table_id"]
        data[f"PrivateCidr{i}"] = entry["cidr"]
    for i, entry in enumerate(report.model):
        data[f"ModelAz{i}"] = entry["az"]
        data[f"ModelRouteTable{i}"] = entry["route_table_id"]
    for i, cidr in enumerate(report.model_cidrs):
        data[f"ModelCidr{i}"] = cidr
    data["Warnings"] = "; ".join(f"{f.subject}: {f.message}" for f in report.warnings)[:1000]
    return {"PhysicalResourceId": f"network-lookup-{inputs.vpc_id}", "Data": data}


def _invoke(lam: Any, function_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Invoke a probe, retrying while a freshly created VPC function is not ready."""
    last: Exception | None = None
    for attempt in range(6):
        try:
            resp = lam.invoke(FunctionName=function_name, Payload=json.dumps(payload).encode())
            body = resp["Payload"].read()
            if resp.get("FunctionError"):
                raise RuntimeError(f"probe {function_name} errored: {body[:500]!r}")
            return json.loads(body or b"{}")
        except Exception as e:  # noqa: BLE001 - retried, then re-raised below
            if "ResourceNotReady" not in str(e) and "Pending" not in str(e):
                raise
            last = e
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"probe {function_name} never became ready: {last}")


def probe(props: dict[str, Any], lam: Any) -> dict[str, Any]:
    functions = _csv(props.get("ProbeFunctions"))
    subnets = _csv(props.get("PrivateSubnetIds"))
    hosts = _csv(props.get("Hosts"))
    problems: list[str] = []
    for function_name, subnet_id in zip(functions, subnets, strict=True):
        results = _invoke(lam, function_name, {"hosts": hosts})
        for host in hosts:
            result = results.get(host) or {"ok": False, "stage": "none", "error": "no result"}
            logger.info(json.dumps({"subnet": subnet_id, "host": host, **result}))
            if not result.get("ok"):
                problems.append(
                    f"- {subnet_id}: cannot reach {host} over HTTPS "
                    f"({result.get('stage')}: {result.get('error')})"
                )
    if problems:
        text = (
            "Egress probe failed: Media Lake needs IPv4 internet access from every private "
            "subnet.\n" + "\n".join(problems) + "\nFix the subnet's route to a NAT gateway, "
            "Transit Gateway or firewall, its network ACL, or DNS, then deploy again."
        )
        raise RuntimeError(text[:_MAX_REASON])
    return {"PhysicalResourceId": f"egress-probe-{props.get('VpcId', '')}", "Data": {}}


def endpoint_subnets(props: dict[str, Any], ec2: Any) -> dict[str, Any]:
    """The private subnets each additional interface endpoint can be placed in."""
    services = {str(k): str(v) for k, v in (props.get("Services") or {}).items()}
    subnet_ids = _csv(props.get("SubnetIds"))
    call = make_call(ec2)
    found = {
        s["SubnetId"]: s for s in call("DescribeSubnets", {"SubnetIds": subnet_ids})["Subnets"]
    }
    offered = call(
        "DescribeVpcEndpointServices",
        {"Filters": [{"Name": "service-name", "Values": sorted(services.values())}]},
    ).get("ServiceDetails", [])
    placed, problems = checks.endpoint_subnets(
        services, [found[i] for i in subnet_ids if i in found], offered
    )
    logger.info(json.dumps({"endpoint_subnets": placed, "problems": problems}))
    if problems:
        text = "VPC endpoint check failed:\n" + "\n".join(problems)
        raise RuntimeError(text[:_MAX_REASON])
    data = {checks.endpoint_attribute(key): ",".join(ids) for key, ids in placed.items()}
    return {"PhysicalResourceId": props.get("Name", "endpoint-subnets"), "Data": data}


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    props = event.get("ResourceProperties", {})
    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": event.get("PhysicalResourceId", "network-lookup")}
    session = boto3.session.Session()
    if props.get("Action") == "probe":
        return probe(props, session.client("lambda", config=_CONFIG))
    if props.get("Action") == "endpoint-subnets":
        return endpoint_subnets(props, session.client("ec2", config=_CONFIG))
    return lookup(props, session.client("ec2", config=_CONFIG))

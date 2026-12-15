"""The ``reports`` bucket is reachable only through prefix-scoped grants.

Query results from every cold-tier workgroup, the cost-analytics workgroup and the
conformed workgroup, plus connector sync manifests and reports, share one bucket.
The isolation between them is the IAM prefix, so this test synthesizes the real app
and fails when

* any IAM statement allows an object action on the whole bucket (``bucket`` or
  ``bucket/*``), or on a key outside the known prefixes,
* ``s3:ListBucket`` is not limited by an ``s3:prefix`` condition,
* a role holds the prefixes of two Athena result domains (apart from the cold-tier
  provisioner, which runs DDL in every domain's workgroup and holds ``athena-cold/``),
* an Athena workgroup writes anywhere but its own prefix of this bucket, or two
  workgroups share a prefix, or
* the bucket carries a bucket-wide expiry, or any bucket besides ``reports`` still
  holds one of the old result locations.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

from tests._app_synth import inherited_env

#: Every key prefix a principal may be granted on the reports bucket.
ALLOWED_OBJECT_PREFIXES = (
    "athena-cold/",
    "athena-cost-analytics/",
    "connector-sync/sync-manifests/",
    "connector-sync/sync-reports/",
)

#: The one principal holding all of ``athena-cold/``: it runs schema DDL in every
#: domain's workgroup.
CROSS_DOMAIN_ROLES = ("ColdTierBucketProvisionerRole",)

OLD_BUCKET_MARKERS = (
    "-cold-",  # per-table Athena results buckets: {prefix}-{domain}-{purpose}-cold-{acct}-{region}
    "cost-analytics-results",
    "connector-sync-1",  # the sync bucket (account ids start with a digit)
    "aws-athena-query-results",
)

_OBJECT_ACTION = re.compile(
    r"^s3:(\*|Get\*|Put\*|Delete\*|GetObject.*|PutObject.*|DeleteObject.*|"
    r"AbortMultipartUpload|ListMultipartUploadParts|RestoreObject|ReplicateObject)$"
)
#: Listing actions that take the ``s3:prefix`` condition key. ``ListBucketMultipartUploads``
#: is deliberately absent: it does not support that key, so conditioning it denies it.
_BUCKET_LIST_ACTION = re.compile(r"^s3:(ListBucket|ListBucketVersions|List\*)$")
_REPORTS_ARN = re.compile(r"arn:aws:s3:::([a-z0-9.-]*-reports-\d{7}-[a-z0-9-]+)(/[^\"]*)?$")

_TEMPLATES: dict[str, dict] = {}


def _render(value, reports_ids: set[str]) -> str:
    """A resource value as one string; the reports bucket's own refs become its ARN."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if "Fn::Join" in value:
            sep, parts = value["Fn::Join"]
            return sep.join(_render(p, reports_ids) for p in parts)
        if "Fn::GetAtt" in value:
            logical = value["Fn::GetAtt"][0]
            if logical in reports_ids:
                return "arn:aws:s3:::REPORTS-BUCKET-reports-0000000-r"
        if "Ref" in value and value["Ref"] in reports_ids:
            return "REPORTS-BUCKET-reports-0000000-r"
        return "{token}"
    return str(value)


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _statements(resource: dict) -> list[dict]:
    props = resource.get("Properties", {})
    docs = []
    if resource["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
        docs.append(props.get("PolicyDocument", {}))
    if resource["Type"] == "AWS::IAM::Role":
        docs += [p.get("PolicyDocument", {}) for p in props.get("Policies", [])]
    return [s for d in docs for s in _as_list(d.get("Statement"))]


def _role_of(resource: dict, logical_id: str) -> list[str]:
    if resource["Type"] == "AWS::IAM::Role":
        return [logical_id]
    return [r["Ref"] for r in _as_list(resource["Properties"].get("Roles")) if "Ref" in r]


@pytest.fixture(scope="module")
def grants(tmp_path_factory):
    """Every allow statement that reaches the reports bucket, from a full app synth.

    Each entry is ``(stack, role, sid, actions, resources, conditions)``.
    """
    infra_root = Path(__file__).resolve().parents[2]
    outdir = tmp_path_factory.mktemp("reports_grants") / "assembly"
    env = {**inherited_env(), "CDK_OUTDIR": str(outdir), "JSII_DEPRECATED": "quiet"}
    result = subprocess.run(
        [sys.executable, str(infra_root / "app.py")],
        cwd=infra_root,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"synth failed:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
    )

    _TEMPLATES.clear()
    found = []
    for template in outdir.glob("*.template.json"):
        stack = template.name[: -len(".template.json")].split("-", 2)[-1]
        body = json.loads(template.read_text())
        resources = body.get("Resources", {})
        _TEMPLATES[stack] = resources
        reports_ids = {
            lid
            for lid, r in resources.items()
            if r["Type"] == "AWS::S3::Bucket"
            and "-reports-" in json.dumps(r["Properties"].get("BucketName", ""))
        }
        for lid, resource in resources.items():
            for statement in _statements(resource):
                if statement.get("Effect") != "Allow":
                    continue
                rendered = [_render(r, reports_ids) for r in _as_list(statement.get("Resource"))]
                if not any(_REPORTS_ARN.match(r) or "-reports-" in r for r in rendered):
                    continue
                roles = _role_of(resource, lid) or [lid]
                for role in roles:
                    found.append(
                        (
                            stack,
                            role,
                            statement.get("Sid", ""),
                            [str(a) for a in _as_list(statement.get("Action"))],
                            rendered,
                            statement.get("Condition", {}),
                        )
                    )
    assert found, "no statement reaches the reports bucket; the synth is not what this expects"
    return found


def _reports_resources(rendered: list[str]) -> list[str]:
    return [r for r in rendered if "-reports-" in r]


def test_no_object_action_on_the_whole_bucket_or_outside_a_known_prefix(grants):
    offenders = []
    for stack, role, sid, actions, rendered, _cond in grants:
        if not any(_OBJECT_ACTION.match(a) for a in actions):
            continue
        for resource in _reports_resources(rendered):
            key = resource.split(":::", 1)[-1].partition("/")[2]
            if not key.startswith(ALLOWED_OBJECT_PREFIXES):
                offenders.append((stack, role, sid, resource))
    assert not offenders, f"object actions outside a known prefix: {offenders}"


def test_bucket_level_list_actions_carry_a_prefix_condition(grants):
    offenders = []
    for stack, role, sid, actions, rendered, cond in grants:
        if not any(_BUCKET_LIST_ACTION.match(a) for a in actions):
            continue
        prefixes = [p for c in cond.values() for k, p in c.items() if k == "s3:prefix"]
        allowed = all(
            all(str(v).startswith(ALLOWED_OBJECT_PREFIXES) for v in _as_list(p)) for p in prefixes
        )
        if not prefixes or not allowed:
            offenders.append((stack, role, sid))
    assert not offenders, f"list actions without an s3:prefix condition: {offenders}"


def test_no_role_holds_two_athena_result_domains(grants):
    domains: dict[tuple[str, str], set[str]] = defaultdict(set)
    for stack, role, _sid, actions, rendered, _cond in grants:
        if not any(_OBJECT_ACTION.match(a) for a in actions):
            continue
        for resource in _reports_resources(rendered):
            key = resource.split(":::", 1)[-1].partition("/")[2]
            parts = key.split("/")
            if parts[0] == "athena-cold":
                # athena-cold/{domain}/{purpose}/* names one domain; athena-cold/* names all.
                domains[(stack, role)].add(parts[1] if len(parts) > 2 else "*")
            elif parts[0] == "athena-cost-analytics":
                domains[(stack, role)].add("cost-analytics")
    offenders = {
        k: sorted(v)
        for k, v in domains.items()
        if (len(v) > 1 or "*" in v) and not any(name in k[1] for name in CROSS_DOMAIN_ROLES)
    }
    assert not offenders, f"roles spanning more than one Athena result domain: {offenders}"


def test_workgroups_write_only_to_their_own_prefix(grants):
    del grants  # fills _TEMPLATES
    locations: dict[str, str] = {}
    for stack, resources in _TEMPLATES.items():
        for lid, r in resources.items():
            if r["Type"] != "AWS::Athena::WorkGroup":
                continue
            config = r["Properties"].get("WorkGroupConfiguration", {})
            out = _render(config.get("ResultConfiguration", {}).get("OutputLocation", ""), set())
            match = re.fullmatch(r"s3://[a-z0-9.-]+-reports-\d{7}-[a-z0-9-]+/(.+/)", out)
            assert match, f"{stack}/{lid} writes outside the reports bucket: {out!r}"
            assert config.get("EnforceWorkGroupConfiguration") is True, f"{stack}/{lid}"
            prefix = match.group(1)
            assert prefix.startswith(("athena-cold/", "athena-cost-analytics/")), prefix
            locations[f"{stack}/{lid}"] = prefix
    assert locations, "no Athena workgroup found"
    for a, pa in locations.items():
        for b, pb in locations.items():
            if a != b:
                assert not pb.startswith(pa), f"{a} ({pa}) overlaps {b} ({pb})"


def test_one_reports_bucket_with_per_prefix_expiry_only(grants):
    del grants
    reports = [
        (stack, r["Properties"])
        for stack, resources in _TEMPLATES.items()
        for r in resources.values()
        if r["Type"] == "AWS::S3::Bucket"
        and "-reports-" in json.dumps(r["Properties"].get("BucketName", ""))
    ]
    assert len(reports) == 1, reports
    stack, props = reports[0]
    assert stack == "DataPlaneStack"
    rules = props["LifecycleConfiguration"]["Rules"]
    expiries = {r["Prefix"]: r["ExpirationInDays"] for r in rules if "ExpirationInDays" in r}
    assert expiries == {"athena-cold/": 7, "athena-cost-analytics/": 30, "connector-sync/": 30}
    assert all("Prefix" in r for r in rules if "ExpirationInDays" in r), (
        "a bucket-wide expiry would cut the longer prefix rules"
    )
    assert props["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] is True
    assert "VersioningConfiguration" not in props


def test_none_of_the_old_buckets_remain(grants):
    del grants
    leftovers = []
    for stack, resources in _TEMPLATES.items():
        for lid, r in resources.items():
            if r["Type"] != "AWS::S3::Bucket":
                continue
            name = json.dumps(r["Properties"].get("BucketName", ""))
            if any(marker in name for marker in OLD_BUCKET_MARKERS) and "-reports-" not in name:
                leftovers.append((stack, lid, name))
    assert not leftovers, leftovers

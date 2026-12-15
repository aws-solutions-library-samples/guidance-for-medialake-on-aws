"""No IAM policy in the synthesized app grants object access on the whole runtime-data bucket.

The bucket holds pipeline executions, agent transcripts (``agent-runs/``), model output
(``models/``) and webhook bodies (``webhooks/``). Each domain's role is granted its own
prefix, and nothing else, so a Lambda that only needs ``executions/`` cannot read an
agent's conversation. A grant on ``<bucket>/*`` (or on a wildcard that includes the bucket)
silently undoes that: this test fails when one appears.

It synthesizes the real app the way ``test_iam_role_ceiling`` does and inspects every
identity policy, inline role policy and bucket policy ``Allow`` statement. Resources are
resolved to a string in which the runtime-data bucket (a ``Ref``/``GetAtt`` of its logical
id, or the SSM parameter holding its name or ARN) is the token ``<RDB>``.

A new broad grant that is genuinely needed is not exempted here; give the role a prefix.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests._app_synth import inherited_env

#: The bucket's SSM parameters, by the name a stack's template parameter defaults to.
_RDB_SSM_SUFFIXES = ("/runtime-data/bucket-name", "/runtime-data/bucket-arn")

#: Object-level S3 actions. A policy action (possibly a wildcard) that matches any of
#: these is an object action; ``s3:GetBucket*`` and ``s3:ListBucket`` are not.
_OBJECT_ACTIONS = (
    "s3:GetObject",
    "s3:GetObjectVersion",
    "s3:GetObjectTagging",
    "s3:GetObjectAttributes",
    "s3:GetObjectAcl",
    "s3:PutObject",
    "s3:PutObjectTagging",
    "s3:PutObjectAcl",
    "s3:DeleteObject",
    "s3:DeleteObjectVersion",
    "s3:DeleteObjectTagging",
    "s3:AbortMultipartUpload",
    "s3:ListMultipartUploadParts",
    "s3:RestoreObject",
)

#: The resource strings that name the whole bucket's objects once resolved.
_WHOLE_BUCKET = re.compile(r"^(?:arn:[^:]*:s3:::)?(?:<RDB>|[^/]*runtime-data[^/]*)/\*$")


def _is_object_action(action: str) -> bool:
    pattern = action.lower()
    return any(fnmatch.fnmatchcase(a.lower(), pattern) for a in _OBJECT_ACTIONS)


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


class _Template:
    """One stack's template, with intrinsic functions resolved just enough to read an ARN."""

    def __init__(self, body: dict) -> None:
        self.resources: dict = body.get("Resources", {})
        self.parameters: dict = body.get("Parameters", {})
        self.bucket_ids = {
            lid
            for lid, r in self.resources.items()
            if r["Type"] == "AWS::S3::Bucket" and _is_runtime_data_name(r["Properties"])
        }
        self.rdb_params = {
            name
            for name, spec in self.parameters.items()
            if spec.get("Type", "").startswith("AWS::SSM::Parameter::Value")
            and str(spec.get("Default", "")).endswith(_RDB_SSM_SUFFIXES)
        }

    def render(self, node) -> str:
        if isinstance(node, str):
            return node
        if isinstance(node, dict) and len(node) == 1:
            ((fn, arg),) = node.items()
            if fn == "Fn::Join":
                sep, parts = arg
                return sep.join(self.render(p) for p in parts)
            if fn == "Ref":
                return "<RDB>" if arg in self.bucket_ids or arg in self.rdb_params else "<?>"
            if fn == "Fn::GetAtt":
                target = arg[0] if isinstance(arg, list) else arg.split(".")[0]
                return "<RDB>" if target in self.bucket_ids else "<?>"
            if fn == "Fn::Sub":
                text = arg if isinstance(arg, str) else arg[0]
                return re.sub(r"\$\{[^}]+\}", "<?>", text)
        return "<?>"

    def statements(self):
        """(owner, statement) for every Allow statement that could grant S3 access."""
        for lid, r in self.resources.items():
            props = r.get("Properties", {})
            docs: list[dict] = []
            if r["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
                docs.append(props.get("PolicyDocument", {}))
            elif r["Type"] == "AWS::IAM::Role":
                docs += [p.get("PolicyDocument", {}) for p in props.get("Policies", [])]
            elif r["Type"] == "AWS::S3::BucketPolicy":
                docs.append(props.get("PolicyDocument", {}))
            for doc in docs:
                for statement in _as_list(doc.get("Statement")):
                    if statement.get("Effect") == "Allow":
                        yield lid, statement


def _is_runtime_data_name(props: dict) -> bool:
    name = json.dumps(props.get("BucketName", ""))
    return "-runtime-data-" in name


def _is_auto_delete_provider(statement: dict) -> bool:
    """The bucket policy CDK adds for ``auto_delete_objects`` (destroy-time emptying).

    Its principal is the stack's ``CustomS3AutoDeleteObjects`` provider role, which
    only runs at stack deletion; no service role is involved.
    """
    principal = statement.get("Principal", {}).get("AWS")
    getatt = principal.get("Fn::GetAtt") if isinstance(principal, dict) else None
    return bool(getatt) and getatt[0].startswith("CustomS3AutoDeleteObjectsCustomResourceProvider")


def whole_bucket_grants(template: _Template, rdb_name: str = "") -> list[str]:
    """Allow statements that give an object action on every object of the runtime-data bucket."""
    found = []
    for owner, statement in template.statements():
        if _is_auto_delete_provider(statement):
            continue
        actions = [a for a in _as_list(statement.get("Action")) if isinstance(a, str)]
        if not any(a == "*" or _is_object_action(a) for a in actions):
            continue
        resources = [template.render(r) for r in _as_list(statement.get("Resource"))]
        for resource in resources:
            if _WHOLE_BUCKET.match(resource):
                found.append(f"{owner}: {sorted(actions)} on {resource}")
        # NotResource on an Allow grants everything not listed: it must list this bucket
        # (constructs.core.s3_grants.outside_platform_buckets does).
        if "NotResource" in statement:
            excluded = [template.render(r) for r in _as_list(statement["NotResource"])]
            probe = f"arn:aws:s3:::{rdb_name or _RDB_PROBE}/any/key"
            if not any(r == "<RDB>/*" or fnmatch.fnmatchcase(probe, r) for r in excluded):
                found.append(f"{owner}: {sorted(actions)} Allow with NotResource")
    return found


#: A runtime-data bucket name in the shape every deployment gives it, to test NotResource
#: exclusions against (they are patterns, not references to the bucket).
_RDB_PROBE = "ml2-dev-runtime-data-1111222-us-east-1"


@pytest.fixture(scope="module")
def templates(tmp_path_factory) -> dict[str, _Template]:
    """Every stack's template from a full app synth, in a subprocess (app.py chdirs)."""
    infra_root = Path(__file__).resolve().parents[2]
    outdir = tmp_path_factory.mktemp("runtime_data_grants") / "assembly"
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
    found = {}
    for path in outdir.glob("*.template.json"):
        stack = path.name[: -len(".template.json")].split("-", 2)[-1]
        found[stack] = _Template(json.loads(path.read_text()))
    assert "DataPlaneStack" in found, "synth produced no DataPlaneStack"
    return found


def test_the_runtime_data_bucket_exists_once_and_the_old_four_are_gone(templates):
    names = []
    for template in templates.values():
        for r in template.resources.values():
            if r["Type"] == "AWS::S3::Bucket":
                names.append(json.dumps(r["Properties"].get("BucketName", "")))
    assert sum("-runtime-data-" in n for n in names) == 1
    for old in ("-pipeline-data-", "-agent-runs-", "-models-async-output-", "-webhook-bodies-"):
        assert not [n for n in names if old in n], f"{old} bucket still synthesized"


def _runtime_data_bucket_name(templates) -> str:
    for r in templates["DataPlaneStack"].resources.values():
        if r["Type"] == "AWS::S3::Bucket" and _is_runtime_data_name(r["Properties"]):
            name = r["Properties"]["BucketName"]
            assert isinstance(name, str), name
            return name
    raise AssertionError("no runtime-data bucket in DataPlaneStack")


def test_no_policy_grants_an_object_action_on_the_whole_runtime_data_bucket(templates):
    rdb = _runtime_data_bucket_name(templates)
    offenders = {
        stack: grants for stack, t in templates.items() if (grants := whole_bucket_grants(t, rdb))
    }
    assert not offenders, "whole-bucket grants on runtime-data:\n" + json.dumps(offenders, indent=2)


def test_the_detector_recognises_a_whole_bucket_grant():
    """Guards the detector: a scan that finds nothing would make the test above pass."""
    body = {
        "Parameters": {
            "P": {
                "Type": "AWS::SSM::Parameter::Value<String>",
                "Default": "/ml2/dev/runtime-data/bucket-name",
            }
        },
        "Resources": {
            "Bad": {
                "Type": "AWS::IAM::Policy",
                "Properties": {
                    "PolicyDocument": {
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": ["s3:GetObject*", "s3:PutObject"],
                                "Resource": {
                                    "Fn::Join": ["", ["arn:aws:s3:::", {"Ref": "P"}, "/*"]]
                                },
                            }
                        ]
                    }
                },
            },
            "Good": {
                "Type": "AWS::IAM::Policy",
                "Properties": {
                    "PolicyDocument": {
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": "s3:GetObject",
                                "Resource": {
                                    "Fn::Join": [
                                        "",
                                        ["arn:aws:s3:::", {"Ref": "P"}, "/agent-runs/*"],
                                    ]
                                },
                            },
                            {
                                "Effect": "Allow",
                                "Action": "s3:ListBucket",
                                "Resource": {"Fn::Join": ["", ["arn:aws:s3:::", {"Ref": "P"}]]},
                            },
                        ]
                    }
                },
            },
            "Literal": {
                "Type": "AWS::IAM::Policy",
                "Properties": {
                    "PolicyDocument": {
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": "s3:PutObject",
                                "Resource": "arn:aws:s3:::ml2-dev-runtime-data-*/*",
                            }
                        ]
                    }
                },
            },
        },
    }
    body["Resources"]["Excludes"] = {
        "Type": "AWS::IAM::Policy",
        "Properties": {
            "PolicyDocument": {
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": "s3:GetObject",
                        "NotResource": ["arn:aws:s3:::ml2-dev-*-1111222-*", "arn:aws:s3:::cdk-*"],
                    }
                ]
            }
        },
    }
    body["Resources"]["ExcludesOthers"] = {
        "Type": "AWS::IAM::Policy",
        "Properties": {
            "PolicyDocument": {
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": "s3:GetObject",
                        "NotResource": ["arn:aws:s3:::ml2-dev-uploads-1111222-*"],
                    }
                ]
            }
        },
    }
    grants = whole_bucket_grants(_Template(body), "ml2-dev-runtime-data-1111222-us-east-1")
    assert not any(g.startswith("Excludes:") for g in grants)
    assert any(g.startswith("ExcludesOthers:") for g in grants)
    grants = [g for g in grants if not g.startswith("ExcludesOthers:")]
    assert len(grants) == 2
    assert any(g.startswith("Bad:") for g in grants)
    assert any(g.startswith("Literal:") for g in grants)

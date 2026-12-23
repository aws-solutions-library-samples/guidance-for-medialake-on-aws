"""Nothing in the synthesized app may hold an object action on the whole ``artifacts`` bucket.

The ``artifacts`` bucket (CoreStack) holds four unrelated kinds of build output under
``layers/``, ``connectors/``, ``node-lambdas/`` and ``nodes-content/``. A grant on
``bucket/*`` would let a layer build overwrite a connector package, or a node manifest
deploy delete a layer, so every grant must name its own prefix.

Checked against a full app synth (same approach as ``test_iam_role_ceiling.py``), so a
grant added anywhere in the app is covered. Two more properties live here because they
need the same assembly:

* every ``BucketDeployment`` into the bucket prunes under ``nodes-content/`` only, because
  a prune deletes whatever else sits under its destination prefix, and
* the deployment handler's role holds nothing outside ``nodes-content/`` (CDK's default
  grants the handler read and write on the whole destination bucket).

The one whole-bucket statement allowed is the CDK auto-delete provider's bucket policy
entry, which only runs when the stack is deleted.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from constants import ArtifactsBucket
from tests._app_synth import is_residue_sweep_policy
from tests.test_ssm_deploy_order import _synthesize_app

#: S3 actions that act on objects (or may, through a wildcard). A bucket-level action
#: such as ``s3:ListBucket`` or ``s3:GetBucketLocation`` is not one.
_OBJECT_ACTION = re.compile(
    r"^s3:(\*|(Get|Put|Delete|Abort|Restore|Replicate|List|BypassGovernance)[A-Za-z]*\*?)$"
)
_BUCKET_ONLY_ACTION = re.compile(
    r"^s3:(ListBucket|ListBucketVersions|ListBucketMultipartUploads|GetBucket[A-Za-z]*|"
    r"PutBucket[A-Za-z]*|DeleteBucket[A-Za-z]*|CreateBucket|HeadBucket)$"
)
_AUTO_DELETE_ROLE = "CustomS3AutoDeleteObjectsCustomResourceProviderRole"
_DEPLOYMENT = "Custom::CDKBucketDeployment"
_PREFIXES = (
    ArtifactsBucket.LAYERS_PREFIX,
    ArtifactsBucket.CONNECTORS_PREFIX,
    ArtifactsBucket.NODE_LAMBDAS_PREFIX,
    ArtifactsBucket.NODES_CONTENT_PREFIX,
)


@pytest.fixture(scope="module")
def assembly(tmp_path_factory) -> dict[str, dict[str, Any]]:
    """``{stack name: template}`` for the whole synthesized app."""
    manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("artifacts_grants"))
    return {
        name: json.loads((Path(outdir) / art["properties"]["templateFile"]).read_text())
        for name, art in manifest["artifacts"].items()
        if art["type"] == "aws:cloudformation:stack"
    }


def _bucket_logical_id(assembly) -> tuple[str, str]:
    """(literal bucket name, logical id) of the one ``artifacts`` bucket."""
    found = [
        (res["Properties"]["BucketName"], logical_id)
        for template in assembly.values()
        for logical_id, res in template["Resources"].items()
        if res["Type"] == "AWS::S3::Bucket"
        and isinstance(res["Properties"].get("BucketName"), str)
        and re.search(r"-artifacts-\d{7}-", res["Properties"]["BucketName"])
        and "modelctl" not in res["Properties"]["BucketName"]
    ]
    assert len(found) == 1, f"expected exactly one artifacts bucket, found {found}"
    return found[0]


def _render(node: Any, logical_id: str) -> str:
    """A CloudFormation value as text, with the bucket's own reference as ``<ARTIFACTS>``."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict) and len(node) == 1:
        (fn, arg), *_ = node.items()
        if fn == "Ref":
            return "<ARTIFACTS>" if arg == logical_id else f"<{arg}>"
        if fn == "Fn::GetAtt":
            ref = arg[0] if isinstance(arg, list) else arg.split(".")[0]
            return "<ARTIFACTS>" if ref == logical_id else f"<{ref}>"
        if fn == "Fn::Join":
            sep, parts = arg
            return sep.join(_render(p, logical_id) for p in parts)
        if fn == "Fn::Sub":
            return arg if isinstance(arg, str) else arg[0]
    return json.dumps(node, sort_keys=True)


def _statements(document: Any) -> list[dict[str, Any]]:
    stmts = document.get("Statement", []) if isinstance(document, dict) else []
    return [stmts] if isinstance(stmts, dict) else list(stmts)


def _listify(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _policy_documents(template: dict[str, Any], stack: str = ""):
    """(owner, document) for every IAM policy and bucket policy in one template.

    The residue sweep's role (see ``is_residue_sweep_policy``) is the one sanctioned
    whole-bucket grant and is skipped.
    """
    for logical_id, res in template["Resources"].items():
        if is_residue_sweep_policy(stack, logical_id):
            continue
        props = res.get("Properties", {})
        if res["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy", "AWS::S3::BucketPolicy"):
            yield logical_id, props.get("PolicyDocument", {})
        elif res["Type"] == "AWS::IAM::Role":
            for policy in props.get("Policies", []):
                yield f"{logical_id}/{policy.get('PolicyName')}", policy.get("PolicyDocument", {})


def _whole_bucket_object_grants(assembly) -> list[str]:
    """Allow statements that give an object action on every key of the artifacts bucket."""
    bucket_name, logical_id = _bucket_logical_id(assembly)
    offenders: list[str] = []
    for stack, template in assembly.items():
        for owner, document in _policy_documents(template, stack):
            for stmt in _statements(document):
                if stmt.get("Effect") != "Allow":
                    continue
                actions = [a for a in _listify(stmt.get("Action", [])) if isinstance(a, str)]
                if not any(
                    _OBJECT_ACTION.match(a) and not _BUCKET_ONLY_ACTION.match(a) for a in actions
                ):
                    continue
                principal = _render(stmt.get("Principal", {}), logical_id)
                if _AUTO_DELETE_ROLE in principal:
                    continue
                for resource in _listify(stmt.get("Resource", [])):
                    text = _render(resource, logical_id).replace(bucket_name, "<ARTIFACTS>")
                    if "<ARTIFACTS>" not in text:
                        continue
                    key_pattern = text.split("<ARTIFACTS>", 1)[1]
                    if key_pattern in ("",):  # bucket-level ARN, no object reach
                        continue
                    if key_pattern.lstrip("/") in ("*", ""):
                        offenders.append(f"{stack}/{owner}: {actions} on {text}")
    return offenders


def test_the_artifacts_bucket_is_in_core_and_the_old_four_are_gone(assembly):
    _, logical_id = _bucket_logical_id(assembly)
    owners = [s for s, t in assembly.items() if logical_id in t["Resources"]]
    assert [s.rsplit("-", 1)[-1] for s in owners] == ["CoreStack"]
    names = [
        res["Properties"].get("BucketName")
        for template in assembly.values()
        for res in template["Resources"].values()
        if res["Type"] == "AWS::S3::Bucket"
    ]
    rendered = json.dumps(names)
    for old in ("layer-artifacts", "connector-artifacts", "node-lambda-artifacts", "nodes-content"):
        assert old not in rendered, f"{old} bucket is still synthesized"


def test_no_policy_allows_an_object_action_on_the_whole_artifacts_bucket(assembly):
    offenders = _whole_bucket_object_grants(assembly)
    assert not offenders, (
        "Grants on the whole artifacts bucket (scope each to its own prefix, "
        f"{_PREFIXES}):\n  " + "\n  ".join(offenders)
    )


def test_the_guard_sees_a_whole_bucket_grant(assembly):
    """Guards the guard: the scan must flag a `bucket/*` statement, not pass vacuously."""
    bucket_name, _ = _bucket_logical_id(assembly)
    stack = next(iter(assembly))
    planted = json.loads(json.dumps(assembly))
    planted[stack]["Resources"]["Planted"] = {
        "Type": "AWS::IAM::Policy",
        "Properties": {
            "PolicyDocument": {
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": ["s3:GetObject*", "s3:PutObject"],
                        "Resource": f"arn:aws:s3:::{bucket_name}/*",
                    }
                ]
            }
        },
    }
    assert _whole_bucket_object_grants(planted)


def test_every_scoped_grant_names_one_of_the_four_prefixes(assembly):
    bucket_name, logical_id = _bucket_logical_id(assembly)
    seen = 0
    for stack, template in assembly.items():
        for owner, document in _policy_documents(template, stack):
            for stmt in _statements(document):
                if stmt.get("Effect") != "Allow" or _AUTO_DELETE_ROLE in _render(
                    stmt.get("Principal", {}), logical_id
                ):
                    continue
                for resource in _listify(stmt.get("Resource", [])):
                    text = _render(resource, logical_id).replace(bucket_name, "<ARTIFACTS>")
                    if "<ARTIFACTS>/" not in text:
                        continue
                    seen += 1
                    key = text.split("<ARTIFACTS>/", 1)[1]
                    assert key.startswith(_PREFIXES), f"{stack}/{owner}: {text}"
    assert seen >= 5, "expected grants from the layer, connector, node and content builds"


def _deployments_into_artifacts(assembly) -> list[tuple[str, str, dict[str, Any]]]:
    bucket_name, _ = _bucket_logical_id(assembly)
    return [
        (stack, logical_id, res["Properties"])
        for stack, template in assembly.items()
        for logical_id, res in template["Resources"].items()
        if res["Type"] == _DEPLOYMENT
        and res["Properties"].get("DestinationBucketName") == bucket_name
    ]


def test_bucket_deployments_into_artifacts_prune_only_under_nodes_content(assembly):
    deployments = _deployments_into_artifacts(assembly)
    assert len(deployments) >= 2, "the nodes and blocks manifest deployments are missing"
    for stack, logical_id, props in deployments:
        prefix = props.get("DestinationBucketKeyPrefix", "")
        assert prefix.startswith(ArtifactsBucket.NODES_CONTENT_PREFIX) and prefix != (
            ArtifactsBucket.NODES_CONTENT_PREFIX.rstrip("/")
        ), (
            f"{stack}/{logical_id} prunes under {prefix!r}; every deployment into the "
            f"artifacts bucket must stay strictly under {ArtifactsBucket.NODES_CONTENT_PREFIX}"
        )
        assert str(props.get("Prune", True)).lower() == "true"


def test_nothing_else_deploys_into_the_artifacts_bucket_root(assembly):
    """A deployment with no prefix would prune (and on delete, remove) the whole bucket."""
    bucket_name, _ = _bucket_logical_id(assembly)
    for stack, template in assembly.items():
        for logical_id, res in template["Resources"].items():
            props = res["Properties"] if res["Type"] == _DEPLOYMENT else {}
            if props.get("DestinationBucketName") == bucket_name:
                assert props.get("DestinationBucketKeyPrefix"), f"{stack}/{logical_id}"


def test_the_deployment_handler_role_is_held_to_nodes_content(assembly):
    """CDK's own grant would give the handler read/write on every key in the bucket."""
    bucket_name, logical_id = _bucket_logical_id(assembly)
    stack, _, _ = _deployments_into_artifacts(assembly)[0]
    template = assembly[stack]
    role_ids = [
        k for k, r in template["Resources"].items() if k.startswith("ContentDeploymentRole")
    ]
    assert role_ids, "the nodes content deployment role is missing"
    reach = []
    for _, document in _policy_documents(template):
        for stmt in _statements(document):
            for resource in _listify(stmt.get("Resource", [])):
                text = _render(resource, logical_id).replace(bucket_name, "<ARTIFACTS>")
                if "<ARTIFACTS>/" in text:
                    reach.append(text.split("<ARTIFACTS>/", 1)[1])
    assert reach, "no grant on the artifacts bucket found in the nodes service stack"
    assert all(r.startswith(ArtifactsBucket.NODES_CONTENT_PREFIX) for r in reach), reach

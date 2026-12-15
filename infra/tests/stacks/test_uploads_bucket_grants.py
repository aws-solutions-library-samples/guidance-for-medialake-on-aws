"""No IAM policy in the app may allow an object action on the whole uploads bucket.

The uploads bucket holds three roots with three different meanings: ``user/`` and
``shared/`` hold registered originals, ``scratch/`` holds files that expire in a day.
Every grant is therefore by root (``…/user/*``), never ``…/*``, so a role that only
needs scratch files cannot read an asset original and a role that reads originals
cannot reach scratch.

Scope: grants that NAME this bucket (its ARN, its name, or a reference to the construct).
Account-wide wildcards (``arn:aws:s3:::*/*``) do not name it. They are the connector and
MediaConvert-read ceilings, which exist because a connector may watch any bucket, and
they are a separate decision. The uploads API's own wildcard is pinned to the Region by
``test_uploads_wildcard_grant_scoping.py``.

The app is synthesized the way ``test_iam_role_ceiling.py`` does it, in a subprocess,
because ``app.py`` changes directory at import and synthesizes at module scope.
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

#: Object-level S3 actions. A bucket-level action (ListBucket, GetBucketLocation) is
#: not a grant on the bytes, so it is not what this test guards.
OBJECT_ACTIONS = (
    "s3:GetObject",
    "s3:GetObjectVersion",
    "s3:GetObjectTagging",
    "s3:GetObjectAttributes",
    "s3:PutObject",
    "s3:PutObjectTagging",
    "s3:DeleteObject",
    "s3:DeleteObjectVersion",
    "s3:AbortMultipartUpload",
    "s3:ListMultipartUploadParts",
    "s3:RestoreObject",
)

#: Names a reference to the uploads bucket that is not spelled out in the ARN: a CDK
#: ``bucket.grant_*`` renders ``Fn::GetAtt [UploadsBucket…, Arn]``.
_UPLOADS_LOGICAL_ID = re.compile(r"\{(?:GetAtt|Ref):UploadsBucket[^}.]*")
#: The bucket's deterministic name (``{prefix}-{env}-uploads-{account7}-{region}``), or a
#: wildcard form of it such as ``…-uploads-*``.
_UPLOADS_NAME = re.compile(r"-uploads-[^/]*$")


def _flatten(node) -> str:
    """A resource value as one string, with references kept as ``{GetAtt:Id.Attr}``."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict) and len(node) == 1:
        (fn, arg), *_ = node.items()
        if fn == "Fn::Join":
            sep, parts = arg
            return sep.join(_flatten(p) for p in parts)
        if fn == "Fn::GetAtt":
            logical, attr = arg if isinstance(arg, list) else arg.split(".", 1)
            return f"{{GetAtt:{logical}.{attr}}}"
        if fn == "Ref":
            return f"{{Ref:{arg}}}"
        if fn == "Fn::Sub":
            return arg if isinstance(arg, str) else arg[0]
        if fn == "Fn::ImportValue":
            return f"{{Import:{_flatten(arg)}}}"
    return json.dumps(node, sort_keys=True)


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _is_object_action(action: str) -> bool:
    return any(fnmatch.fnmatchcase(known, action) for known in OBJECT_ACTIONS)


def _whole_uploads_objects(resource: str) -> bool:
    """Whether ``resource`` is every object in the uploads bucket (``…/*``)."""
    if not resource.endswith("/*"):
        return False
    bucket_part = resource[: -len("/*")]
    return bool(_UPLOADS_LOGICAL_ID.search(bucket_part) or _UPLOADS_NAME.search(bucket_part))


def violations(statements: list[tuple[str, dict]]) -> list[str]:
    """Every statement that lets an object action reach the whole uploads bucket.

    ``statements`` is ``(where, statement)``. Pure, so the matcher can be checked
    against statements known to be bad.
    """
    found = []
    for where, stmt in statements:
        if stmt.get("Effect") != "Allow" or "Principal" in stmt:
            continue
        actions = [a for a in _as_list(stmt.get("Action")) if isinstance(a, str)]
        if not any(_is_object_action(a) for a in actions):
            continue
        for raw in _as_list(stmt.get("Resource")):
            resource = _flatten(raw)
            if _whole_uploads_objects(resource):
                found.append(f"{where}: {resource} grants {sorted(actions)}")
    return found


def _policy_statements(resources: dict, stack: str) -> list[tuple[str, dict]]:
    """Every identity-policy statement of a template: policies, managed policies, inline."""
    out = []
    for lid, res in resources.items():
        props = res.get("Properties", {})
        docs = []
        if res["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
            docs.append(props.get("PolicyDocument", {}))
        elif res["Type"] == "AWS::IAM::Role":
            docs += [p.get("PolicyDocument", {}) for p in props.get("Policies", [])]
        for doc in docs:
            out += [(f"{stack}/{lid}", s) for s in _as_list(doc.get("Statement"))]
    return out


@pytest.fixture(scope="module")
def synthesized(tmp_path_factory) -> dict[str, dict]:
    infra_root = Path(__file__).resolve().parents[2]
    outdir = tmp_path_factory.mktemp("uploads_grants") / "assembly"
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
    templates = {
        t.name[: -len(".template.json")].split("-", 2)[-1]: json.loads(t.read_text())
        for t in outdir.glob("*.template.json")
    }
    assert templates, "synth produced no templates"
    return templates


def test_no_policy_grants_an_object_action_on_the_whole_uploads_bucket(synthesized):
    statements = []
    for stack, body in synthesized.items():
        statements += _policy_statements(body.get("Resources", {}), stack)
    assert statements, "no IAM statements found; the assembly is not what this test expects"
    assert not violations(statements)


def test_the_uploads_api_reaches_the_bucket_by_root(synthesized):
    """Not vacuous: the grants that replaced the whole-bucket ones exist, by root."""
    statements = _policy_statements(synthesized["UploadsServiceStack"]["Resources"], "Uploads")
    text = json.dumps([s for _, s in statements])
    for root in ("user", "shared", "scratch"):
        assert "-uploads-" in text and f"/{root}/*" in text, root


def test_the_matcher_catches_a_whole_bucket_grant():
    bucket = "ml2-dev-uploads-1111222-us-east-1"
    cdk_grant = {
        "Effect": "Allow",
        "Action": ["s3:GetObject*", "s3:PutObject"],
        "Resource": [{"Fn::Join": ["", [{"Fn::GetAtt": ["UploadsBucketABC123", "Arn"]}, "/*"]]}],
    }
    bad = [
        (
            "a",
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{bucket}/*"},
        ),
        (
            "b",
            {"Effect": "Allow", "Action": "s3:*", "Resource": "arn:aws:s3:::ml2-dev-uploads-*/*"},
        ),
        ("c", cdk_grant),
    ]
    assert len(violations(bad)) == 3


def test_the_matcher_allows_roots_bucket_level_actions_and_unnamed_wildcards():
    bucket = "ml2-dev-uploads-1111222-us-east-1"
    ok = [
        (
            "roots",
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject"],
                "Resource": [f"arn:aws:s3:::{bucket}/user/*", f"arn:aws:s3:::{bucket}/scratch/*"],
            },
        ),
        (
            "list",
            {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": f"arn:aws:s3:::{bucket}"},
        ),
        (
            "ceiling",
            {
                "Effect": "Allow",
                "Action": "s3:GetObject",
                "Resource": "arn:aws:s3:::*/*",
                "Condition": {"StringEquals": {"aws:RequestedRegion": ["us-east-1"]}},
            },
        ),
        ("deny", {"Effect": "Deny", "Action": "s3:*", "Resource": f"arn:aws:s3:::{bucket}/*"}),
    ]
    assert violations(ok) == []

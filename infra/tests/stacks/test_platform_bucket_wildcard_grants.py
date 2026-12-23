"""No wildcard S3 grant reaches a bucket the platform owns.

Connectors, downloads, uploads and pipeline nodes work on buckets whose names are
unknown at deploy time, so their grants are wildcards. A wildcard that also covers
the platform's own buckets lets those roles reach agent transcripts, webhook bodies,
query results and deployable code, and the per-bucket guards
(``test_*_bucket_grants.py``) cannot see it, because the statement never names the
bucket. This test closes that gap. It synthesizes the real app and fails when

* an ``Allow`` statement in an IAM policy, a managed policy (permissions boundaries
  included) or an inline role policy carries a bucket or object action on a resource
  pattern that matches a platform bucket without naming it,
* an ``Allow`` with ``NotResource`` leaves a platform bucket out of its exclusions, or
* the app has a bucket that ``PlatformBuckets.NAMES`` does not list, which would leave
  it unprotected.

A pattern *names* a bucket when it matches exactly one platform bucket and spells out
the deployment prefix, the environment and the start of the bucket's name before its
first wildcard. ``arn:aws:s3:::<prefix>-<env>-derived-*/*`` names a bucket;
``arn:aws:s3:::*/*``, ``arn:aws:s3:::<prefix>-<env>-*`` and ``*`` do not.

The fix for an offender is ``constructs.core.s3_grants.outside_platform_buckets`` for
the wildcard part, plus a statement that names the bucket and prefix for anything the
role needs inside a platform bucket. Policies built at run time (per-pipeline roles,
connector worker roles) are not in the synthesized app; their generators carry their
own tests.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

import pytest

from constants import PlatformBuckets
from tests._app_synth import shared_app_assembly

#: ``s3:`` actions that never act on a bucket or an object, so a wildcard resource is the
#: only thing they can take. ``GetBucketLocation`` does act on a bucket but returns its
#: region and nothing else. Compared case-insensitively; a wildcard action never matches
#: this list, so ``s3:List*`` is treated as reaching buckets.
_NOT_A_BUCKET_ACTION = frozenset(
    a.lower()
    for a in (
        "s3:ListAllMyBuckets",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:CreateJob",
        "s3:DescribeJob",
        "s3:ListJobs",
        "s3:UpdateJobStatus",
        "s3:UpdateJobPriority",
        "s3:GetJobTagging",
        "s3:PutJobTagging",
        "s3:DeleteJobTagging",
        "s3:GetAccountPublicAccessBlock",
        "s3:PutAccountPublicAccessBlock",
    )
)

_OPAQUE = "\x00token\x00"


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _render(value, bucket_names: dict[str, str]) -> str:
    """A CloudFormation resource value as the string IAM would compare.

    A reference to a bucket in the same template becomes its name or ARN. Anything that
    cannot be known from the template (an SSM parameter, an import) becomes an opaque
    token that matches nothing, so it is neither flagged nor counted as an exclusion.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if "Fn::Join" in value:
            sep, parts = value["Fn::Join"]
            return sep.join(_render(p, bucket_names) for p in parts)
        if "Fn::Sub" in value:
            body = value["Fn::Sub"]
            body = body if isinstance(body, str) else body[0]
            return re.sub(r"\$\{AWS::Partition\}", "aws", body)
        if "Ref" in value:
            ref = value["Ref"]
            if ref == "AWS::Partition":
                return "aws"
            if ref in bucket_names:
                return bucket_names[ref]
        if "Fn::GetAtt" in value:
            logical, attr = value["Fn::GetAtt"][0], value["Fn::GetAtt"][1]
            if logical in bucket_names and attr == "Arn":
                return f"arn:aws:s3:::{bucket_names[logical]}"
    return _OPAQUE


def _matches(pattern: str, arn: str) -> bool:
    """IAM resource matching: ``*`` is any run of characters (``/`` included), ``?`` one."""
    if pattern == "*":
        return True
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, arn) is not None


def _probes(bucket: str) -> tuple[str, str]:
    return (f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/some/key")


def _buckets_matched(pattern: str, buckets: list[str]) -> list[str]:
    return [b for b in buckets if any(_matches(pattern, probe) for probe in _probes(b))]


def _names_a_bucket(pattern: str, buckets: list[str], stem: str) -> bool:
    """True when ``pattern`` reaches exactly one platform bucket and spells it out."""
    matched = _buckets_matched(pattern, buckets)
    if len(matched) != 1:
        return False
    literal_head = re.split(r"[*?]", pattern, maxsplit=1)[0]
    return literal_head.startswith(stem) and len(literal_head) > len(stem)


def _bucket_actions(statement: dict) -> list[str]:
    """The statement's actions that can act on a bucket or an object."""
    found = []
    for action in _as_list(statement.get("Action")):
        action = str(action)
        if action == "*" or (
            action.lower().startswith("s3:") and action.lower() not in _NOT_A_BUCKET_ACTION
        ):
            found.append(action)
    return found


def offending_resources(statement: dict, buckets: list[str], stem: str) -> list[str]:
    """Why ``statement`` breaks the rule, as a list of reasons; empty when it does not.

    ``statement`` carries already-rendered ``Resource`` / ``NotResource`` strings.
    """
    if statement.get("Effect") != "Allow" or not _bucket_actions(statement):
        return []
    if "NotResource" in statement:
        exclusions = _as_list(statement["NotResource"])
        uncovered = [
            b
            for b in buckets
            if not all(any(_matches(p, probe) for p in exclusions) for probe in _probes(b))
        ]
        return [f"NotResource does not exclude {b}" for b in uncovered]
    return [
        f"{pattern} reaches {len(_buckets_matched(pattern, buckets))} platform bucket(s)"
        for pattern in _as_list(statement.get("Resource"))
        if _buckets_matched(pattern, buckets) and not _names_a_bucket(pattern, buckets, stem)
    ]


def _statements(resource: dict) -> list[dict]:
    props = resource.get("Properties", {})
    docs = []
    if resource["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
        docs.append(props.get("PolicyDocument", {}))
    if resource["Type"] == "AWS::IAM::Role":
        docs += [p.get("PolicyDocument", {}) for p in props.get("Policies", [])]
    return [s for d in docs for s in _as_list(d.get("Statement"))]


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    """``(templates, buckets)`` from a full app synth.

    ``templates`` maps a stack's short name to its resources. ``buckets`` is every
    ``AWS::S3::Bucket`` name in the app. A subprocess for the same reason as
    ``test_iam_role_ceiling``: ``app.py`` changes cwd at import and synthesizes at
    module scope.
    """
    del tmp_path_factory  # the assembly is synthesized once per run, see tests/_app_synth.py
    outdir = shared_app_assembly()
    templates: dict[str, dict] = {}
    buckets: list[str] = []
    for template in sorted(outdir.glob("*.template.json")):
        stack = template.name[: -len(".template.json")].split("-", 2)[-1]
        resources = json.loads(template.read_text()).get("Resources", {})
        templates[stack] = resources
        for resource in resources.values():
            if resource["Type"] == "AWS::S3::Bucket":
                name = _render(resource.get("Properties", {}).get("BucketName"), {})
                assert name != _OPAQUE, f"{stack} has a bucket without a literal name"
                buckets.append(name)
    assert buckets, "synth produced no buckets; the assembly is not what this test expects"
    return templates, sorted(buckets)


def _split(bucket: str) -> tuple[str, str, str]:
    """``(stem, name, account7)`` of ``{prefix}-{env}-{name}-{account7}-{region}``."""
    for name in sorted(PlatformBuckets.NAMES, key=len, reverse=True):
        found = re.fullmatch(rf"(.+?-.+?)-{re.escape(name)}-(\d{{7}})-[a-z0-9-]+", bucket)
        if found:
            return found.group(1), name, found.group(2)
    raise AssertionError(
        f"bucket {bucket!r} is not in PlatformBuckets.NAMES. Add its name segment there, "
        "or wildcard grants will reach it."
    )


def test_every_bucket_in_the_app_is_registered(app):
    _templates, buckets = app
    assert sorted(_split(b)[1] for b in buckets) == sorted(PlatformBuckets.NAMES)


def test_the_exclusion_patterns_cover_every_bucket_and_spare_everything_else(app):
    _templates, buckets = app
    stem, _name, account = _split(buckets[0])
    prefix, environment = stem.rsplit("-", 1)
    patterns = PlatformBuckets.arn_patterns(prefix, environment, account)
    for bucket in buckets:
        for probe in _probes(bucket):
            assert any(_matches(p, probe) for p in patterns), f"{probe} is not excluded"
    # A satellite region's copy shares the name up to the region.
    satellite = f"arn:aws:s3:::{stem}-artifacts-{account}-eu-west-1/layers/x.zip"
    assert any(_matches(p, satellite) for p in patterns)
    # The CDK bootstrap staging bucket holds deployable code.
    assert any(_matches(p, "arn:aws:s3:::cdk-hnb659fds-assets-000000000000-r/x") for p in patterns)
    # A customer's bucket stays reachable, even one that shares the prefix, the
    # environment, or a platform bucket's name under another account.
    for other in (
        "customer-live-channel",
        f"{stem}-archive",
        f"{stem}-uploads-9999999-us-east-1",
    ):
        for probe in _probes(other):
            assert not any(_matches(p, probe) for p in patterns), f"{probe} must stay reachable"


def test_no_wildcard_grant_reaches_a_platform_bucket(app):
    templates, buckets = app
    stem = f"arn:aws:s3:::{_split(buckets[0])[0]}-"
    offenders: dict[str, list[str]] = defaultdict(list)
    for stack, resources in templates.items():
        bucket_names = {
            lid: _render(r["Properties"]["BucketName"], {})
            for lid, r in resources.items()
            if r["Type"] == "AWS::S3::Bucket"
        }
        for lid, resource in resources.items():
            for statement in _statements(resource):
                rendered = dict(statement)
                for key in ("Resource", "NotResource"):
                    if key in statement:
                        rendered[key] = [_render(r, bucket_names) for r in _as_list(statement[key])]
                reasons = offending_resources(rendered, buckets, stem)
                if reasons:
                    actions = ",".join(a.removeprefix("s3:") for a in _bucket_actions(statement))
                    offenders[stack].append(
                        f"{lid} [{statement.get('Sid', 'no sid')}] {actions[:90]}: "
                        f"{'; '.join(sorted(set(reasons)))[:160]}"
                    )
    report = "\n".join(
        f"\n{stack} ({len(lines)}):\n  " + "\n  ".join(lines)
        for stack, lines in sorted(offenders.items())
    )
    assert not offenders, (
        "wildcard S3 grants reach platform buckets. Use "
        "constructs.core.s3_grants.outside_platform_buckets for the wildcard, and name the "
        f"bucket and prefix for anything needed inside one:{report}"
    )


class TestDetector:
    """The detector is the guard, so it is tested against statements it must and must not flag."""

    BUCKETS = [
        "p-e-derived-1111222-us-east-1",
        "p-e-runtime-data-1111222-us-east-1",
        "p-e-uploads-1111222-us-east-1",
    ]
    STEM = "arn:aws:s3:::p-e-"

    def _reasons(self, **statement) -> list[str]:
        return offending_resources({"Effect": "Allow", **statement}, self.BUCKETS, self.STEM)

    @pytest.mark.parametrize(
        "resource",
        ["*", "arn:aws:s3:::*", "arn:aws:s3:::*/*", "arn:aws:s3:::p-e-*", "arn:aws:s3:::p-e-*/*"],
    )
    def test_a_wildcard_is_flagged(self, resource):
        assert self._reasons(Action=["s3:GetObject", "s3:ListBucket"], Resource=[resource])

    @pytest.mark.parametrize(
        "resource",
        [
            "arn:aws:s3:::p-e-runtime-data-1111222-us-east-1/executions/*",
            "arn:aws:s3:::p-e-runtime-data-1111222-us-east-1",
            "arn:aws:s3:::p-e-derived-*/*",
            "arn:aws:s3:::customer-live-channel/*",
            _OPAQUE,
        ],
    )
    def test_a_named_bucket_or_another_bucket_is_not(self, resource):
        assert not self._reasons(Action=["s3:GetObject"], Resource=[resource])

    def test_a_wildcard_beside_a_named_bucket_is_still_flagged(self):
        resources = ["arn:aws:s3:::p-e-uploads-1111222-us-east-1/user/*", "arn:aws:s3:::*/*"]
        assert self._reasons(Action="s3:PutObject", Resource=resources)

    def test_actions_that_touch_no_bucket_may_take_a_wildcard(self):
        assert not self._reasons(Action=["s3:ListAllMyBuckets", "s3:CreateJob"], Resource="*")
        assert not self._reasons(Action="s3:GetBucketLocation", Resource="arn:aws:s3:::*")
        assert not self._reasons(Action="sqs:SendMessage", Resource="*")

    def test_a_wildcard_action_is_treated_as_reaching_buckets(self):
        assert self._reasons(Action="s3:List*", Resource="*")
        assert self._reasons(Action="*", Resource="*")

    def test_not_resource_must_exclude_every_bucket_and_its_objects(self):
        full = PlatformBuckets.arn_patterns("p", "e", "1111222")
        assert not self._reasons(Action="s3:GetObject", NotResource=full)
        partial = ["arn:aws:s3:::p-e-runtime-data-1111222-*"]
        assert len(self._reasons(Action="s3:GetObject", NotResource=partial)) == 2
        bucket_only = [f"arn:aws:s3:::{b}" for b in self.BUCKETS]
        assert self._reasons(Action="s3:GetObject", NotResource=bucket_only)

    def test_a_landing_bucket_name_is_outside_every_exclusion_pattern(self):
        """``{prefix}-{env}-connector-{shortId}-x{7 hex}`` must match neither the exact
        platform patterns nor the compact ``{prefix}-{env}-*-{account7}-*``, so the Assets
        service, pipelines and nodes read it through their outside-platform grants."""
        import fnmatch

        for suffix in ("x1a2b3c4", "x0000000", "xfffffff", "x1111222"):
            arn = f"arn:aws:s3:::p-e-connector-abc12345-{suffix}"
            for pattern in (
                *PlatformBuckets.arn_patterns("p", "e", "1111222"),
                *PlatformBuckets.compact_arn_patterns("p", "e", "1111222"),
            ):
                assert not fnmatch.fnmatchcase(arn, pattern), (arn, pattern)
                assert not fnmatch.fnmatchcase(f"{arn}/key", pattern), (arn, pattern)

    def test_a_deny_is_never_an_offender(self):
        assert not offending_resources(
            {"Effect": "Deny", "Action": "s3:*", "Resource": "*"}, self.BUCKETS, self.STEM
        )

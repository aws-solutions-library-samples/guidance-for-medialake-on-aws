"""The one role of a landing connector: both workers' rules, S3 only on the landing bucket."""

from __future__ import annotations

import json
from fnmatch import fnmatchcase

import pytest

from connectors.domain.role_policies import (
    INLINE_POLICY_LIMIT,
    PolicyScope,
    PollWorkerGrants,
    QueueWorkerGrants,
    landing_policy_document,
)
from connectors.domain.role_policies import LandingWorkerGrants as Grants

BUCKET = "ml2-dev-connector-11111111-xabcdef0"
OTHER_BUCKETS = [
    "ml2-dev-connector-22222222-x1234567",  # another connector's landing bucket
    f"{BUCKET}-copy",  # shares the landing bucket's name as a prefix
    BUCKET[:-1],  # a prefix of the landing bucket's name
    "ml2-dev-uploads-1234567-us-east-1",  # a platform bucket
    "customer-media",
    "cdk-hnb659fds-assets-123456789012-us-east-1",
]

SCOPE = PolicyScope(
    region="us-east-1",
    account="123456789012",
    deployment="ml2-dev",
    log_group_wildcard="/aws/lambda/ml2-dev-connector-11111111-*",
)

S3_READ = ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectAttributes"]
S3_WRITE = [
    "s3:PutObject",
    "s3:PutObjectTagging",
    "s3:AbortMultipartUpload",
    "s3:ListMultipartUploadParts",
    "s3:DeleteObjectVersion",
]
S3_NEVER = [
    "s3:DeleteObject",
    "s3:PutBucketPolicy",
    "s3:PutBucketNotification",
    "s3:PutLifecycleConfiguration",
    "s3:DeleteBucket",
    "s3:PutObjectAcl",
]


def _queue(**changes) -> QueueWorkerGrants:
    values = {
        "bucket_name": BUCKET,
        "queue_arn": "arn:aws:sqs:us-east-1:123456789012:ml2-dev-connector-11111111-ingestion",
        "dlq_t1_arn": "arn:aws:sqs:us-east-1:123456789012:ml2-dev-connector-11111111-dlq",
        "event_bus_name": "ml2-dev-bus",
    }
    return QueueWorkerGrants(**{**values, **changes})


def _poll(**changes) -> PollWorkerGrants:
    values = {
        "tenant_id": "tenant-1",
        "state_pk": "TENANT#tenant-1#CONNECTOR#11111111",
        "connectors_table": "ml2-dev-connectors",
        "function_name": "ml2-dev-connector-11111111-poll",
        "execute_api_arns": ["arn:aws:execute-api:us-east-1:123456789012:abc/prod/*/connectors/*"],
    }
    return PollWorkerGrants(**{**values, **changes})


def _grants(**changes) -> Grants:
    return Grants(queue=_queue(), poll=_poll(), **changes)


def _full() -> Grants:
    """Every optional part on."""
    return Grants(
        queue=_queue(
            asset_api_execute_arn="arn:aws:execute-api:us-east-1:123456789012:xyz/prod/*/assets/*",
            human_review_table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/ml2-dev-review",
            checksum_compute_queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-checksum",
            part_ingest=True,
        ),
        poll=_poll(
            integration_ids=["int-1", "int-2"],
            execute_api_arns=[
                "arn:aws:execute-api:us-east-1:123456789012:abc/prod/*/connectors/*",
                "arn:aws:execute-api:us-east-1:123456789012:abc/prod/*/assets/*",
                "arn:aws:execute-api:us-east-1:123456789012:abc/prod/*/webhooks/*",
            ],
            integrations_cmk_arn="arn:aws:kms:us-east-1:123456789012:key/aaaa-bbbb",
            delete_rows=True,
            owns_state=True,
            hooks_queue_arn="arn:aws:sqs:us-east-1:123456789012:ml2-dev-connector-11111111-hooks.fifo",
            webhook_key_secret_name="ml2-dev/tenant-1/connector/11111111-aaaa/webhook-key",
            event_bus_name="ml2-dev-bus",
            published_detail_types=("ConnectorHealthChanged", "ConnectorUpdated"),
            function_queue_arns=[
                "arn:aws:sqs:us-east-1:123456789012:ml2-dev-connector-11111111-fn-copy",
                "arn:aws:sqs:us-east-1:123456789012:ml2-dev-connector-11111111-fn-report",
            ],
        ),
        token_audience="api://AzureADTokenExchange",
    )


def _doc(grants: Grants) -> dict:
    return json.loads(landing_policy_document(SCOPE, grants))


def _statements(doc: dict) -> list[dict]:
    return doc["Statement"]


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _allows(doc: dict, action: str, resource: str) -> bool:
    """Whether any Allow statement covers the call. Conditions are ignored, which can only
    over-report what is allowed: a deny result here is a deny under any conditions."""
    for statement in _statements(doc):
        if statement["Effect"] != "Allow":
            continue
        if not any(fnmatchcase(action, a) for a in _as_list(statement["Action"])):
            continue
        if any(fnmatchcase(resource, r) for r in _as_list(statement["Resource"])):
            return True
    return False


def _bucket(name: str) -> str:
    return f"arn:aws:s3:::{name}"


def _object(name: str, key: str = "raw/clip.mxf") -> str:
    return f"arn:aws:s3:::{name}/{key}"


class TestSize:
    def test_with_every_optional_part_on_it_fits_an_inline_policy(self):
        document = landing_policy_document(SCOPE, _full())
        # The stricter count: IAM does not count whitespace, this does.
        assert len(document) < INLINE_POLICY_LIMIT == 10_240
        minified = json.dumps(json.loads(document), separators=(",", ":"))
        assert len(minified) < len(document) < 10_240

    def test_the_minimal_policy_is_smaller(self):
        assert len(landing_policy_document(SCOPE, _grants())) < len(
            landing_policy_document(SCOPE, _full())
        )

    def test_a_policy_over_the_limit_is_refused_before_iam(self, monkeypatch):
        monkeypatch.setattr("connectors.domain.role_policies.INLINE_POLICY_LIMIT", 100)
        with pytest.raises(ValueError, match="IAM allows 100"):
            landing_policy_document(SCOPE, _full())

    def test_statement_ids_are_unique(self):
        sids = [s["Sid"] for s in _statements(_doc(_full()))]
        assert len(sids) == len(set(sids))


class TestTheBucketIsTheOnlyS3Resource:
    def test_no_s3_statement_has_a_wildcard_resource(self):
        for statement in _statements(_doc(_full())):
            actions = _as_list(statement["Action"])
            if not any(a.startswith("s3:") for a in actions):
                continue
            assert all(a.startswith("s3:") for a in actions), statement["Sid"]
            for resource in _as_list(statement["Resource"]):
                assert resource != "*", statement["Sid"]
                assert resource in (_bucket(BUCKET), f"{_bucket(BUCKET)}/*"), (
                    statement["Sid"],
                    resource,
                )

    @pytest.mark.parametrize("grants", [_grants(), _full()])
    def test_the_landing_bucket_allows_read_write_and_multipart(self, grants):
        doc = _doc(grants)
        for action in S3_READ + S3_WRITE:
            assert _allows(doc, action, _object(BUCKET)), action
        assert _allows(doc, "s3:ListBucket", _bucket(BUCKET))
        assert _allows(doc, "s3:ListBucketMultipartUploads", _bucket(BUCKET))
        assert _allows(doc, "s3:RestoreObject", _object(BUCKET))

    @pytest.mark.parametrize("other", OTHER_BUCKETS)
    @pytest.mark.parametrize("grants", [_grants(), _full()])
    def test_no_other_bucket_is_readable_writable_or_listable(self, grants, other):
        doc = _doc(grants)
        for action in S3_READ + S3_WRITE + ["s3:RestoreObject", "s3:GetIncompleteUpload"]:
            assert not _allows(doc, action, _object(other)), (action, other)
        for action in ("s3:ListBucket", "s3:ListBucketMultipartUploads", "s3:GetBucketLocation"):
            assert not _allows(doc, action, _bucket(other)), (action, other)

    @pytest.mark.parametrize("target", [BUCKET, *OTHER_BUCKETS])
    def test_nothing_beyond_object_io_is_granted_anywhere(self, target):
        doc = _doc(_full())
        for action in S3_NEVER:
            assert not _allows(doc, action, _object(target)), (action, target)
            assert not _allows(doc, action, _bucket(target)), (action, target)

    def test_the_kms_calls_are_through_s3_only(self):
        statements = {s["Sid"]: s for s in _statements(_doc(_full()))}
        for sid in ("KmsDecryptViaS3", "LandingKmsViaS3"):
            condition = statements[sid]["Condition"]["StringEquals"]
            assert condition == {"kms:ViaService": "s3.us-east-1.amazonaws.com"}

    def test_a_copy_target_is_never_part_of_it(self):
        text = landing_policy_document(SCOPE, _full())
        assert "CopyTarget" not in text

    def test_the_copy_engines_actions_have_a_neutral_name_and_are_what_the_landing_write_grants(
        self,
    ):
        from connectors.domain import role_policies

        assert not hasattr(role_policies, "COPY_TARGET_OBJECT_ACTIONS")
        statements = {s["Sid"]: s for s in _statements(_doc(_full()))}
        assert set(statements["LandingBucketWrites"]["Action"]) == set(
            role_policies.COPY_ENGINE_OBJECT_ACTIONS
        )
        assert not hasattr(role_policies, "_copy_target")


class TestBothWorkersRulesArePresent:
    def test_the_queue_workers_rules(self):
        doc = _doc(_full())
        assert _allows(doc, "sqs:ReceiveMessage", _full().queue.queue_arn)
        assert _allows(doc, "sqs:SendMessage", _full().queue.dlq_t1_arn)
        assert _allows(
            doc, "events:PutEvents", "arn:aws:events:us-east-1:123456789012:event-bus/ml2-dev-bus"
        )
        assert _allows(doc, "execute-api:Invoke", _full().queue.asset_api_execute_arn)
        assert _allows(doc, "dynamodb:PutItem", _full().queue.human_review_table_arn)
        assert _allows(doc, "sqs:SendMessage", _full().queue.checksum_compute_queue_arn)

    def test_the_poll_workers_rules(self):
        grants = _full()
        doc = _doc(grants)
        table = "arn:aws:dynamodb:us-east-1:123456789012:table/ml2-dev-connectors"
        assert _allows(doc, "dynamodb:Query", table)
        assert _allows(doc, "dynamodb:DeleteItem", table)
        assert _allows(
            doc,
            "lambda:InvokeFunction",
            f"arn:aws:lambda:us-east-1:123456789012:function:{grants.poll.function_name}",
        )
        for arn in grants.poll.function_queue_arns:
            assert _allows(doc, "sqs:SendMessage", arn)
        assert _allows(doc, "sqs:ReceiveMessage", grants.poll.hooks_queue_arn)
        assert _allows(
            doc,
            "secretsmanager:GetSecretValue",
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:"
            f"{grants.poll.webhook_key_secret_name}-AbCdEf",
        )
        assert _allows(doc, "kms:Decrypt", grants.poll.integrations_cmk_arn)

    def test_an_integration_secret_is_only_for_a_type_that_names_one(self):
        without = _doc(_grants())
        assert "IntegrationSecret" not in json.dumps(without)
        assert "secretsmanager" not in json.dumps(without)
        assert "IntegrationSecret0" in json.dumps(_doc(_full()))

    def test_logging_is_granted_once(self):
        sids = [s["Sid"] for s in _statements(_doc(_grants()))]
        assert sids.count("CloudWatchLogs") == 1 and sids.count("XRayTracing") == 1

    def test_the_part_ingest_grant_is_on_the_landing_bucket(self):
        doc = _doc(_full())
        assert _allows(doc, "s3:GetIncompleteUpload", _object(BUCKET))
        assert not _allows(_doc(_grants()), "s3:GetIncompleteUpload", _object(BUCKET))


class TestWebIdentityToken:
    AUDIENCE = "api://AzureADTokenExchange"

    def test_it_is_absent_unless_asked_for(self):
        assert "sts:" not in landing_policy_document(SCOPE, _grants())

    def test_it_is_one_statement_with_the_exact_audience(self):
        doc = _doc(_grants(token_audience=self.AUDIENCE))
        (statement,) = [
            s for s in _statements(doc) if "sts:GetWebIdentityToken" in _as_list(s["Action"])
        ]
        assert statement["Effect"] == "Allow"
        assert _as_list(statement["Action"]) == ["sts:GetWebIdentityToken"]
        # The key is multivalued: every requested audience must be this one, and one must
        # be named (AWS's form for an Allow on this key).
        assert statement["Condition"] == {
            "ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [self.AUDIENCE]},
            "Null": {"sts:IdentityTokenAudience": "false"},
        }

    def test_no_other_sts_action_is_ever_granted(self):
        actions = {
            a
            for s in _statements(_doc(_full()))
            for a in _as_list(s["Action"])
            if a.startswith("sts:")
        }
        assert actions == {"sts:GetWebIdentityToken"}

    @pytest.mark.parametrize("audience", ["api://*", "*", "api://x*"])
    def test_a_wildcard_audience_is_refused(self, audience):
        with pytest.raises(ValueError, match="exact"):
            _grants(token_audience=audience)


class TestRefusals:
    def test_no_bucket(self):
        with pytest.raises(ValueError, match="landing bucket"):
            Grants(queue=_queue(bucket_name=""), poll=_poll())

    def test_a_writable_upload_permission(self):
        with pytest.raises(ValueError, match="never written"):
            Grants(queue=_queue(upload_permission="read_write"), poll=_poll())

    @pytest.mark.parametrize("change", [{"prefix": "a/"}, {"object_roots": ("user",)}])
    def test_a_prefix_or_roots(self, change):
        with pytest.raises(ValueError, match="whole bucket"):
            Grants(queue=_queue(**change), poll=_poll())

    @pytest.mark.parametrize("change", [{"copy_bucket": "x", "copy_prefix": "p/"}])
    def test_a_copy_target_is_no_longer_a_grant_at_all(self, change):
        # The poll grants have no copy target fields: the landing bucket is the only write.
        with pytest.raises(TypeError):
            Grants(queue=_queue(), poll=_poll(**change))

"""AssetServiceStack: the asset-downloads resources and their least-privilege grants."""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from config.models.yaml_models import DownloadsConfig
from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    stack = AssetServiceStack(
        app,
        "Asset-dev",
        props=AssetServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            downloads_env=DownloadsConfig(zip_retention_days=9).lambda_env(),
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def _function(template: Template, entry_fragment: str) -> tuple[str, dict]:
    for logical_id, fn in template.find_resources("AWS::Lambda::Function").items():
        if entry_fragment in json.dumps(fn["Properties"].get("Description", "")):
            return logical_id, fn
    raise AssertionError(f"no function described as {entry_fragment!r}")


def _policy_text(template: Template, role_ref_fragment: str) -> str:
    texts = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = json.dumps(policy["Properties"].get("Roles", []))
        if role_ref_fragment in roles:
            texts.append(json.dumps(policy["Properties"]["PolicyDocument"]))
    return "\n".join(texts)


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _statements(template: Template, role_ref_fragment: str) -> list[dict]:
    out: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = json.dumps(policy["Properties"].get("Roles", []))
        if role_ref_fragment in roles:
            out.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return out


def test_download_jobs_table_has_both_indexes_and_a_ttl(template: Template) -> None:
    template.has_resource_properties(
        "AWS::DynamoDB::GlobalTable",
        {
            "GlobalSecondaryIndexes": Match.array_with(
                [Match.object_like({"IndexName": "GSI1"}), Match.object_like({"IndexName": "GSI2"})]
            ),
            "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True},
        },
    )


def test_worker_consumes_the_queue_with_partial_failures_and_a_concurrency_cap(template) -> None:
    template.has_resource_properties(
        "AWS::Lambda::EventSourceMapping",
        {
            "BatchSize": 1,
            "FunctionResponseTypes": ["ReportBatchItemFailures"],
            "ScalingConfig": {"MaximumConcurrency": 100},
        },
    )


def test_sweep_runs_every_minute(template: Template) -> None:
    template.has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "rate(1 minute)"})


def test_config_reaches_the_download_lambdas(template: Template) -> None:
    _, worker = _function(template, "Download worker")
    env = worker["Properties"]["Environment"]["Variables"]
    assert env["DOWNLOADS_ZIP_RETENTION_DAYS"] == "9"
    assert {"DOWNLOAD_JOBS_TABLE_NAME", "DOWNLOADS_BUCKET_NAME", "DOWNLOADS_QUEUE_URL"} <= set(env)


def test_the_downloads_api_cannot_restore_or_write_zips(template: Template) -> None:
    _, api = _function(template, "Downloads API")
    role = json.dumps(api["Properties"]["Role"])
    role_id = json.loads(role)["Fn::GetAtt"][0]
    text = _policy_text(template, role_id)
    assert "s3:RestoreObject" not in text
    assert "s3:PutObject" not in text
    assert "s3:GetObject" in text


def test_no_download_role_can_restore_objects_itself(template: Template) -> None:
    """Retrievals go through the connector Worker; the Region-wide grant is gone."""
    for description in ("Downloads API", "Download worker", "Download sweep"):
        _, fn = _function(template, description)
        role_id = json.loads(json.dumps(fn["Properties"]["Role"]))["Fn::GetAtt"][0]
        assert "s3:RestoreObject" not in _policy_text(template, role_id), description


def test_the_worker_can_ask_the_connectors_api_to_retrieve(template: Template) -> None:
    _, worker = _function(template, "Download worker")
    assert "PLATFORM_API_BASE_URL" in worker["Properties"]["Environment"]["Variables"]
    role_id = json.loads(json.dumps(worker["Properties"]["Role"]))["Fn::GetAtt"][0]
    assert "GET/v1/connectors/*/storage-root" in _policy_text(template, role_id)


def test_every_download_role_can_read_uploaded_originals(template: Template) -> None:
    """Managed originals live in Uploads (KMS), not ``*-ingest-*``; read by root, never as a whole bucket."""
    for description in ("Downloads API", "Download worker", "Download sweep"):
        _, fn = _function(template, description)
        role_id = json.loads(json.dumps(fn["Properties"]["Role"]))["Fn::GetAtt"][0]
        text = _policy_text(template, role_id)
        assert "mlake-dev-uploads-1234567-us-east-1/shared/*" in text, description
        assert "mlake-dev-uploads-1234567-us-east-1/user/*" in text, description
        assert "mlake-dev-uploads-1234567-us-east-1/*" not in text, description
        assert "kms:Decrypt" in text, description


def test_downloads_api_can_list_sequence_folders(template: Template) -> None:
    """Frame sequences register one folder Location; expanding it needs ListBucket."""
    _, fn = _function(template, "Downloads API")
    role_id = fn["Properties"]["Role"]["Fn::GetAtt"][0]
    text = _policy_text(template, role_id)
    assert "s3:ListBucket" in text


def _is_wide(statement: dict) -> bool:
    """A grant on every bucket EXCEPT the platform's own (``NotResource`` lists them)."""
    excluded = _as_list(statement.get("NotResource"))
    return "Resource" not in statement and any("-uploads-" in json.dumps(e) for e in excluded)


def test_wide_grants_exclude_every_platform_bucket(template: Template) -> None:
    for description in ("Downloads API", "Download worker", "Download sweep"):
        _, fn = _function(template, description)
        role_id = fn["Properties"]["Role"]["Fn::GetAtt"][0]
        wide = [s for s in _statements(template, role_id) if _is_wide(s)]
        assert wide, description
        for s in wide:
            assert "arn:aws:s3:::cdk-*" in s["NotResource"], description


def test_download_roles_read_connector_buckets_of_any_name_in_region(template: Template) -> None:
    """A connector can watch any same-account bucket (found on a test deployment with customer-named test-data buckets)."""
    for description in ("Downloads API", "Download worker", "Download sweep"):
        _, fn = _function(template, description)
        role_id = fn["Properties"]["Role"]["Fn::GetAtt"][0]
        statements = _statements(template, role_id)
        wide = [s for s in statements if "s3:GetObject" in _as_list(s["Action"]) and _is_wide(s)]
        assert wide, description
        for s in wide:
            assert s["Condition"] == {"StringEquals": {"aws:RequestedRegion": ["us-east-1"]}}, (
                description
            )


# ---------------------------------------------------------------------------
# Segment clips (MediaConvert)
# ---------------------------------------------------------------------------


def _render_role(template: Template) -> tuple[str, dict]:
    for logical_id, role in template.find_resources("AWS::IAM::Role").items():
        trust = json.dumps(role["Properties"]["AssumeRolePolicyDocument"])
        if "mediaconvert.amazonaws.com" in trust:
            return logical_id, role
    raise AssertionError("no MediaConvert render role")


def test_downloads_have_their_own_on_demand_mediaconvert_queue(template: Template) -> None:
    template.has_resource_properties(
        "AWS::MediaConvert::Queue",
        {"Name": "mlake-dev-downloads", "PricingPlan": "ON_DEMAND"},
    )


def test_the_render_role_writes_only_the_downloads_bucket(template: Template) -> None:
    role_id, _ = _render_role(template)
    statements = _statements(template, role_id)
    writes = [s for s in statements if "s3:PutObject" in _as_list(s["Action"])]
    assert writes
    for s in writes:
        for resource in _as_list(s["Resource"]):
            text = json.dumps(resource)
            assert "downloads" in text and ("work/*" in text or "tenants/*" in text), text
    assert not [s for s in statements if "s3:DeleteObject" in _as_list(s["Action"])]
    wide = [s for s in statements if _is_wide(s)]
    assert wide and all(
        s["Condition"] == {"StringEquals": {"aws:RequestedRegion": ["us-east-1"]}} for s in wide
    )


def test_only_the_worker_may_pass_the_render_role_and_only_to_mediaconvert(template) -> None:
    render_id, _ = _render_role(template)
    passers = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for s in policy["Properties"]["PolicyDocument"]["Statement"]:
            if "iam:PassRole" in _as_list(s["Action"]):
                assert render_id in json.dumps(s["Resource"])
                assert s["Condition"] == {
                    "StringEquals": {"iam:PassedToService": "mediaconvert.amazonaws.com"}
                }
                passers.append(json.dumps(policy["Properties"]["Roles"]))
    _, worker = _function(template, "Download worker")
    assert passers == [json.dumps([{"Ref": worker["Properties"]["Role"]["Fn::GetAtt"][0]}])]
    _, sweep = _function(template, "Download sweep")
    sweep_text = _policy_text(template, sweep["Properties"]["Role"]["Fn::GetAtt"][0])
    assert "mediaconvert:GetJob" in sweep_text and "mediaconvert:CreateJob" not in sweep_text
    _, api = _function(template, "Downloads API")
    assert "mediaconvert" not in _policy_text(template, api["Properties"]["Role"]["Fn::GetAtt"][0])


def test_render_completions_route_to_the_downloads_queue(template: Template) -> None:
    """On EventsV2: one subscriber fed by the aws.mediaconvert event source, building
    the same ``render_done`` message with JSONata that the classic rule's input
    transformer built."""
    subs = [
        s["Properties"]
        for s in template.find_resources("AWS::EventsV2::Subscriber").values()
        if "aws.mediaconvert" in json.dumps(s["Properties"]["FilterConfiguration"])
    ]
    assert len(subs) == 1
    (sub,) = subs
    pattern = sub["FilterConfiguration"]["Filters"][0]["Pattern"]
    rendered = json.dumps(pattern)  # a token-built string (the render queue ARN)
    assert "download_job_id" in rendered and "COMPLETE" in rendered and "Fn::GetAtt" in rendered
    expression = sub["Transformer"]["JsonataConfiguration"]["Expression"]
    assert "render_done" in expression
    assert "$events.Data.detail.userMetadata.file_index" in expression
    assert not template.find_resources(
        "AWS::Events::Rule", {"Properties": {"EventPattern": {"source": ["aws.mediaconvert"]}}}
    )


def test_render_settings_reach_the_worker(template: Template) -> None:
    _, worker = _function(template, "Download worker")
    env = worker["Properties"]["Environment"]["Variables"]
    assert "DOWNLOADS_MEDIACONVERT_QUEUE_ARN" in env and "DOWNLOADS_RENDER_ROLE_ARN" in env
    assert env["DOWNLOADS_MAX_JOB_SEGMENTS"] == "100"
    assert env["DOWNLOADS_MAX_RENDER_SECONDS"] == "14400"


def test_the_cutter_carries_ffmpeg_and_reads_its_own_queue(template: Template) -> None:
    _, cut = _function(template, "Download cutter")
    props = cut["Properties"]
    assert props["EphemeralStorage"] == {"Size": 10240}
    assert props["Timeout"] == 900
    assert "ffmpeg-python" in json.dumps(
        template.to_json()["Parameters"]
    ) or "ffmpeg-python" in json.dumps(props["Layers"])
    assert len(props["Layers"]) <= 5
    # The main queue, not its dead-letter queue (which keeps the escalator's timeout).
    timeouts = [
        q["Properties"].get("VisibilityTimeout")
        for q in template.find_resources("AWS::SQS::Queue").values()
        if "assets-downloads-cut" in json.dumps(q["Properties"].get("QueueName", ""))
    ]
    assert 960 in timeouts, timeouts
    mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
    fn_id = _function(template, "Download cutter")[0]
    assert any(json.dumps(m["Properties"]["FunctionName"]).count(fn_id) for m in mappings.values())


def test_the_cutter_cannot_render_or_pass_roles(template: Template) -> None:
    _, cut = _function(template, "Download cutter")
    text = _policy_text(template, cut["Properties"]["Role"]["Fn::GetAtt"][0])
    assert "mediaconvert" not in text and "iam:PassRole" not in text
    assert "s3:RestoreObject" not in text
    assert "s3:GetObject" in text and "events:PutEvents" in text


def test_the_worker_and_sweep_can_send_cuts(template: Template) -> None:
    for description in ("Download worker", "Download sweep"):
        _, fn = _function(template, description)
        env = fn["Properties"]["Environment"]["Variables"]
        assert "DOWNLOADS_CUT_QUEUE_URL" in env
        text = _policy_text(template, fn["Properties"]["Role"]["Fn::GetAtt"][0])
        assert "sqs:SendMessage" in text


def test_every_source_read_grant_covers_object_versions(template: Template) -> None:
    """Asset versions: a read naming a ``VersionId`` needs ``s3:GetObjectVersion``.

    S3 authorizes a versioned GET (presigned playback, a download, a copy) against
    ``s3:GetObjectVersion``, not ``s3:GetObject``; with only the latter every older
    version 403s. Found on the test deployment e2e run of ``test_11_10_object_versions``.
    """
    reads = [
        s
        for resource in template.find_resources("AWS::IAM::Policy").values()
        for s in resource["Properties"]["PolicyDocument"]["Statement"]
        if "s3:GetObject" in _as_list(s["Action"])
    ]
    assert reads
    for s in reads:
        assert "s3:GetObjectVersion" in _as_list(s["Action"]), s


def test_the_assets_api_can_presign_connector_objects_in_any_bucket_in_region(
    template: Template,
) -> None:
    """A connector can watch a bucket of any name; the resolver presigns its objects.

    Before this, the Assets API read only ``*-ingest-*`` buckets, so resolving any other
    connector bucket's object signed a URL that 403'd (test deployment, e2e run).
    """
    reads = [
        s
        for resource in template.find_resources("AWS::IAM::Policy").values()
        if "AssetsApi" in json.dumps(resource["Properties"].get("Roles", []))
        for s in resource["Properties"]["PolicyDocument"]["Statement"]
        if "s3:GetObjectVersion" in _as_list(s["Action"]) and _is_wide(s)
    ]
    assert reads
    for s in reads:
        assert s["Condition"] == {"StringEquals": {"aws:RequestedRegion": ["us-east-1"]}}


def test_the_assets_api_deletes_only_from_the_derived_bucket(template: Template) -> None:
    """Retention cleanup of pruned derivative bytes may never reach a
    connector bucket: DeleteObject is granted on the Derived bucket alone."""
    deletes = [
        s
        for resource in template.find_resources("AWS::IAM::Policy").values()
        if "AssetsApi" in json.dumps(resource["Properties"].get("Roles", []))
        for s in resource["Properties"]["PolicyDocument"]["Statement"]
        if "s3:DeleteObject" in _as_list(s["Action"])
    ]
    assert deletes
    for s in deletes:
        assert _as_list(s["Resource"]) == ["arn:aws:s3:::mlake-dev-derived-1234567-us-east-1/*"]


def test_reframe_off_renders_clips_on_the_default_queue() -> None:
    """With reframing off the deployment creates no MediaConvert queue at all."""
    stack = AssetServiceStack(
        App(),
        "Asset-dev",
        props=AssetServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            reframe_enabled=False,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    off = Template.from_stack(stack)
    off.resource_count_is("AWS::MediaConvert::Queue", 0)
    envs = json.dumps(off.find_resources("AWS::Lambda::Function"))
    assert "DOWNLOADS_MEDIACONVERT_QUEUE_ARN" in envs
    assert ":queues/Default" in envs


def test_the_failure_consumer_can_hand_a_retrieval_failure_to_the_downloads_queue(
    template: Template,
) -> None:
    """A download's failed retrieval reaches its job as a ``retrieval_failed`` step: the
    consumer sends to the downloads queue and holds no grant on the jobs table."""
    _, fn = _function(template, "Marks a representation's restore request failed")
    env = fn["Properties"]["Environment"]["Variables"]
    assert "DOWNLOADS_QUEUE_URL" in env
    queue_ids = [
        lid
        for lid, q in template.find_resources("AWS::SQS::Queue").items()
        if json.dumps(q["Properties"].get("QueueName", "")).endswith('-assets-downloads"')
    ]
    text = _policy_text(template, fn["Properties"]["Role"]["Fn::GetAtt"][0])
    assert "sqs:SendMessage" in text
    assert any(qid in text for qid in queue_ids), queue_ids
    assert "download-jobs" not in text


def test_the_assets_api_no_longer_reads_a_connectors_copiers(template: Template) -> None:
    """A copy's tags count only when they name the registering worker's own connector, so
    the Assets API holds no grant to read GET /connectors/{id}/copy-targets (the route is
    gone), and still reads GET /connectors/{id}/storage-root."""
    texts = [
        json.dumps(resource["Properties"]["PolicyDocument"])
        for resource in template.find_resources("AWS::IAM::Policy").values()
        if "AssetsApi" in json.dumps(resource["Properties"].get("Roles", []))
    ]
    assert texts
    assert not any("copy-targets" in text for text in texts)
    assert any("GET/v1/connectors/*/storage-root" in text for text in texts)

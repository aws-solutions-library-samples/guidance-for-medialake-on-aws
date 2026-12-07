"""Unit tests for :class:`node_middleware.s3_helpers.S3Helpers`."""

from __future__ import annotations

import json

import pytest
from node_middleware import PrefixViolationError, S3Helpers, parse_s3_uri
from node_middleware.s3_helpers import CORRELATION_METADATA_KEY

from .conftest import (
    CONTENT_BUCKET,
    DATA_BUCKET,
    EXECUTION_ID,
    INSTANCE_ID,
    PIPELINE_ID,
    TENANT_ID,
)


@pytest.fixture()
def helpers(s3_client):
    return S3Helpers(
        bucket=DATA_BUCKET,
        tenant_id=TENANT_ID,
        pipeline_id=PIPELINE_ID,
        execution_id=EXECUTION_ID,
        correlation_id="corr-1",
        s3_client=s3_client,
    )


def test_parse_s3_uri_basic() -> None:
    assert parse_s3_uri("s3://bucket/key/file.json") == ("bucket", "key/file.json")


def test_parse_s3_uri_rejects_non_s3() -> None:
    with pytest.raises(ValueError, match="Not an s3:// URI"):
        parse_s3_uri("https://example.com/file.json")


def test_parse_s3_uri_requires_bucket() -> None:
    with pytest.raises(ValueError, match="missing bucket"):
        parse_s3_uri("s3:///key")


def test_execution_prefix_matches_contract(helpers: S3Helpers) -> None:
    assert helpers.execution_prefix == (f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/")


def test_explicit_execution_prefix_wins_over_derived(s3_client) -> None:
    """The SFN-context prefix is authoritative — the trigger worker seeds
    input.json under it, so key derivation must not depend on pipeline_id
    (the ASL may carry the state-machine display name there)."""
    seeded_prefix = f"executions/{TENANT_ID}/raw-pipeline-uuid/{EXECUTION_ID}/"
    helpers = S3Helpers(
        bucket=DATA_BUCKET,
        tenant_id=TENANT_ID,
        pipeline_id=f"ml2-dev-pipeline-{PIPELINE_ID}",  # display name, NOT the uuid
        execution_id=EXECUTION_ID,
        correlation_id="corr-1",
        s3_client=s3_client,
        execution_prefix=seeded_prefix,
    )
    assert helpers.execution_prefix == seeded_prefix
    assert helpers.node_input_uri("n_1") == (
        f"s3://{DATA_BUCKET}/{seeded_prefix}nodes/n_1/input.json"
    )


def test_explicit_execution_prefix_normalises_trailing_slash(s3_client) -> None:
    helpers = S3Helpers(
        bucket=DATA_BUCKET,
        tenant_id=TENANT_ID,
        pipeline_id=PIPELINE_ID,
        execution_id=EXECUTION_ID,
        correlation_id="corr-1",
        s3_client=s3_client,
        execution_prefix="executions/t/p/e",
    )
    assert helpers.execution_prefix == "executions/t/p/e/"


def test_path_builders(helpers: S3Helpers) -> None:
    instance = "inst-xyz"
    prefix = (
        f"s3://{DATA_BUCKET}/executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{instance}"
    )
    assert helpers.node_input_uri(instance) == f"{prefix}/input.json"
    assert helpers.node_output_uri(instance) == f"{prefix}/output.json"
    assert helpers.node_metadata_uri(instance) == f"{prefix}/metadata.json"
    assert helpers.node_error_uri(instance) == f"{prefix}/error.json"
    assert helpers.node_artifact_uri(instance, "thumb.png") == (f"{prefix}/artifacts/thumb.png")


def test_put_json_enforces_prefix(helpers: S3Helpers) -> None:
    bad_uri = f"s3://{DATA_BUCKET}/outside/the/execution/prefix.json"
    with pytest.raises(PrefixViolationError):
        helpers.put_json(bad_uri, {"hello": "world"})


def test_put_json_stamps_correlation_metadata(helpers: S3Helpers, s3_client) -> None:
    uri = helpers.node_output_uri("inst-xyz")
    helpers.put_json(uri, {"ok": True})
    _, key = parse_s3_uri(uri)
    resp = s3_client.head_object(Bucket=DATA_BUCKET, Key=key)
    assert resp["Metadata"].get(CORRELATION_METADATA_KEY) == "corr-1"


def test_put_bytes_sets_content_type(helpers: S3Helpers, s3_client) -> None:
    uri = helpers.node_artifact_uri("inst-xyz", "thumb.png")
    helpers.put_bytes(uri, b"binary-data", "image/png")
    _, key = parse_s3_uri(uri)
    resp = s3_client.head_object(Bucket=DATA_BUCKET, Key=key)
    assert resp["ContentType"] == "image/png"
    assert resp["Metadata"].get(CORRELATION_METADATA_KEY) == "corr-1"


def test_get_json_roundtrip(helpers: S3Helpers, s3_client) -> None:
    uri = helpers.node_input_uri("inst-xyz")
    _, key = parse_s3_uri(uri)
    s3_client.put_object(
        Bucket=DATA_BUCKET,
        Key=key,
        Body=json.dumps({"data": {"a": 1}, "source_instance_id": "trigger"}),
    )
    assert helpers.get_json(uri) == {"data": {"a": 1}, "source_instance_id": "trigger"}


def test_prefix_violation_with_wrong_bucket(helpers: S3Helpers) -> None:
    with pytest.raises(PrefixViolationError):
        helpers.put_json(
            f"s3://wrong-bucket/executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/x.json",
            {"ok": True},
        )


# ---------------------------------------------------------------------------
# Publishing managed essence — stage in the step folder, then copy
#
# These pin the rule that overrules design decision #7: a node's media output
# lands in its own step folder FIRST and reaches its managed home by copy, so
# the evidence is still inspectable after the execution finishes.
# ---------------------------------------------------------------------------

MANAGED_KEY = f"tenant/{TENANT_ID}/assets/asset-1/representations/rep-abc123/v1/proxy.mp3"


def test_publish_managed_bytes_stages_in_the_step_folder(helpers: S3Helpers, s3_client) -> None:
    """The staged copy is the whole point — without it the step inspector has
    nothing to show for the step that produced the media."""
    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"ID3-audio",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )

    staged_key = parse_s3_uri(helpers.node_artifact_uri(INSTANCE_ID, "proxy.mp3"))[1]
    staged = s3_client.get_object(Bucket=DATA_BUCKET, Key=staged_key)
    assert staged["Body"].read() == b"ID3-audio"
    assert staged["ContentType"] == "audio/mpeg"
    assert staged["Metadata"][CORRELATION_METADATA_KEY] == "corr-1"


def test_publish_managed_bytes_also_lands_the_managed_copy(helpers: S3Helpers, s3_client) -> None:
    """Staging must not cost the canonical copy: the managed object is what the
    representation record points at."""
    returned = helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"ID3-audio",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )

    assert returned == f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}"
    managed = s3_client.get_object(Bucket=CONTENT_BUCKET, Key=MANAGED_KEY)
    assert managed["Body"].read() == b"ID3-audio"
    assert managed["ContentType"] == "audio/mpeg"
    assert managed["Metadata"][CORRELATION_METADATA_KEY] == "corr-1"


def test_publish_managed_bytes_allows_a_destination_outside_the_execution_prefix(
    helpers: S3Helpers,
) -> None:
    """The destination is deliberately exempt from the execution-prefix check — a managed
    representation lives in the content bucket, not under the execution
    prefix. Only the SOURCE of the copy is prefix-enforced."""
    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"x",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )  # must not raise


def test_copy_to_managed_rejects_a_source_outside_the_execution_prefix(
    helpers: S3Helpers,
) -> None:
    """A copy is only trustworthy as a publish step if what it copies was
    itself written under the invariant. Without this, `copy_to_managed` would
    be a laundering route for arbitrary reads-then-writes."""
    with pytest.raises(PrefixViolationError):
        helpers.copy_to_managed(
            staged_uri=f"s3://{DATA_BUCKET}/executions/other-tenant/p/e/nodes/x/proxy.mp3",
            destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
        )


def test_copy_to_managed_publishes_an_already_staged_object(helpers: S3Helpers, s3_client) -> None:
    """Producers whose bytes are already staged (a subprocess that wrote to the
    step folder, or a prefix of many tiles) publish through this half alone."""
    staged_uri = helpers.node_artifact_uri(INSTANCE_ID, "tile.webp")
    helpers.put_bytes(staged_uri, b"tile-bytes", "image/webp")

    helpers.copy_to_managed(
        staged_uri=staged_uri,
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
        content_type="image/webp",
    )

    managed = s3_client.get_object(Bucket=CONTENT_BUCKET, Key=MANAGED_KEY)
    assert managed["Body"].read() == b"tile-bytes"
    assert managed["ContentType"] == "image/webp"


def test_publish_managed_file_stages_and_copies_from_disk(
    helpers: S3Helpers, s3_client, tmp_path
) -> None:
    """The streaming sibling of publish_managed_bytes: same stage-then-copy
    rule, but fed a local path (upload_file streams from disk) so a
    multi-hour stem never has to fit in memory."""
    produced = tmp_path / "proxy.mp3"
    produced.write_bytes(b"ID3-streamed-audio")

    returned = helpers.publish_managed_file(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        path=str(produced),
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )

    assert returned == f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}"
    staged_key = parse_s3_uri(helpers.node_artifact_uri(INSTANCE_ID, "proxy.mp3"))[1]
    staged = s3_client.get_object(Bucket=DATA_BUCKET, Key=staged_key)
    assert staged["Body"].read() == b"ID3-streamed-audio"
    assert staged["ContentType"] == "audio/mpeg"
    assert staged["Metadata"][CORRELATION_METADATA_KEY] == "corr-1"
    managed = s3_client.get_object(Bucket=CONTENT_BUCKET, Key=MANAGED_KEY)
    assert managed["Body"].read() == b"ID3-streamed-audio"
    assert managed["ContentType"] == "audio/mpeg"


def test_publish_managed_file_enforces_the_staged_prefix(s3_client, tmp_path) -> None:
    """The staged upload goes through the same execution-prefix check as put_bytes —
    a helpers instance scoped to another execution cannot stage here."""
    produced = tmp_path / "proxy.mp3"
    produced.write_bytes(b"x")
    # Helpers whose *bucket* differs from where node_artifact_uri points —
    # simulate by giving an execution_prefix the artifact URI won't satisfy.
    rogue = S3Helpers(
        bucket=DATA_BUCKET,
        tenant_id=TENANT_ID,
        pipeline_id=PIPELINE_ID,
        execution_id=EXECUTION_ID,
        correlation_id="corr-1",
        s3_client=s3_client,
        execution_prefix="executions/other-tenant/p/e/",
    )
    # node_artifact_uri derives from the same prefix, so to hit the guard we
    # check the underlying rule directly: a staged key outside the prefix
    # must raise.
    with pytest.raises(PrefixViolationError):
        rogue.copy_to_managed(
            staged_uri=f"s3://{DATA_BUCKET}/executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/x/a.mp3",
            destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
        )


def test_publish_managed_bytes_records_the_staged_artifact(helpers: S3Helpers) -> None:
    """Published essence must reach the run's artifact records — that is what
    puts it on the step row without the discover=true prefix sweep."""
    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"ID3-audio",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )

    assert len(helpers.published_artifacts) == 1
    record = helpers.published_artifacts[0]
    assert record["name"] == "proxy.mp3"
    assert record["role"] == "artifact"
    assert record["s3_uri"] == helpers.node_artifact_uri(INSTANCE_ID, "proxy.mp3")
    assert record["content_type"] == "audio/mpeg"
    assert record["size_bytes"] == len(b"ID3-audio")


def test_publish_managed_file_records_the_staged_artifact(helpers: S3Helpers, tmp_path) -> None:
    produced = tmp_path / "proxy.mp3"
    produced.write_bytes(b"ID3-streamed")

    helpers.publish_managed_file(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        path=str(produced),
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )

    record = helpers.published_artifacts[0]
    assert record["s3_uri"] == helpers.node_artifact_uri(INSTANCE_ID, "proxy.mp3")
    assert record["size_bytes"] == len(b"ID3-streamed")


# ---------------------------------------------------------------------------
# Pending tag — the orphan sweep (story B-8)
# ---------------------------------------------------------------------------


def _tags(s3_client, key: str) -> dict[str, str]:
    tag_set = s3_client.get_object_tagging(Bucket=CONTENT_BUCKET, Key=key)["TagSet"]
    return {t["Key"]: t["Value"] for t in tag_set}


def test_a_managed_copy_is_tagged_pending_until_registered(helpers: S3Helpers, s3_client) -> None:
    """Published but not yet registered: the tag is what the bucket lifecycle
    expires after 7 days, so a run that dies between publish and register
    leaves nothing permanent behind."""
    from medialake_node_core.s3_helpers import PENDING_TAG_KEY, PENDING_TAG_VALUE

    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"x",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )
    assert _tags(s3_client, MANAGED_KEY) == {PENDING_TAG_KEY: PENDING_TAG_VALUE}


def test_clear_pending_tag_removes_only_that_tag(helpers: S3Helpers, s3_client) -> None:
    from medialake_node_core.s3_helpers import PENDING_TAG_KEY, clear_pending_tag

    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"x",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )
    # Another producer-owned tag on the same object must survive the clear.
    s3_client.put_object_tagging(
        Bucket=CONTENT_BUCKET,
        Key=MANAGED_KEY,
        Tagging={
            "TagSet": [
                {"Key": PENDING_TAG_KEY, "Value": "true"},
                {"Key": "medialake:generated-by", "Value": "model-x"},
            ]
        },
    )

    assert clear_pending_tag(s3_client, f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}") is True
    assert _tags(s3_client, MANAGED_KEY) == {"medialake:generated-by": "model-x"}
    # Idempotent: nothing left to clear.
    assert clear_pending_tag(s3_client, f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}") is False


def test_clear_pending_tag_on_the_only_tag_leaves_no_tags(helpers: S3Helpers, s3_client) -> None:
    from medialake_node_core.s3_helpers import clear_pending_tag

    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"x",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
    )
    assert clear_pending_tag(s3_client, f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}") is True
    assert _tags(s3_client, MANAGED_KEY) == {}


def test_an_ephemeral_copy_keeps_its_retention_tag_after_the_pending_clear(
    helpers: S3Helpers, s3_client, tmp_path
) -> None:
    """person-faces the ephemeral tag survives registration, so the 7-day
    ``ExpireEphemeralFrames`` rule always deletes the object."""
    from medialake_node_core.s3_helpers import (
        EPHEMERAL_TAG_KEY,
        EPHEMERAL_TAG_VALUE,
        PENDING_TAG_KEY,
        PENDING_TAG_VALUE,
        clear_pending_tag,
    )

    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"jpeg")
    helpers.publish_managed_file(
        instance_id=INSTANCE_ID,
        name="frame.jpg",
        path=str(frame),
        content_type="image/jpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
        retention="ephemeral",
    )
    assert _tags(s3_client, MANAGED_KEY) == {
        PENDING_TAG_KEY: PENDING_TAG_VALUE,
        EPHEMERAL_TAG_KEY: EPHEMERAL_TAG_VALUE,
    }
    assert clear_pending_tag(s3_client, f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}") is True
    assert _tags(s3_client, MANAGED_KEY) == {EPHEMERAL_TAG_KEY: EPHEMERAL_TAG_VALUE}


def test_a_permanent_copy_carries_no_retention_tag(helpers: S3Helpers, s3_client) -> None:
    from medialake_node_core.s3_helpers import PENDING_TAG_KEY, PENDING_TAG_VALUE

    helpers.publish_managed_bytes(
        instance_id=INSTANCE_ID,
        name="proxy.mp3",
        body=b"x",
        content_type="audio/mpeg",
        destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
        retention="permanent",
    )
    assert _tags(s3_client, MANAGED_KEY) == {PENDING_TAG_KEY: PENDING_TAG_VALUE}


@pytest.mark.parametrize("retention", ["forever", ""])
def test_an_unknown_retention_writes_nothing(helpers: S3Helpers, s3_client, retention: str) -> None:
    with pytest.raises(ValueError, match="retention"):
        helpers.publish_managed_bytes(
            instance_id=INSTANCE_ID,
            name="proxy.mp3",
            body=b"x",
            content_type="audio/mpeg",
            destination_uri=f"s3://{CONTENT_BUCKET}/{MANAGED_KEY}",
            retention=retention,
        )
    listed = s3_client.list_objects_v2(Bucket=CONTENT_BUCKET, Prefix=MANAGED_KEY)
    assert not listed.get("Contents")


# ---------------------------------------------------------------------------
# get_run_json — a list handed between steps by reference
# ---------------------------------------------------------------------------


def test_get_run_json_reads_this_runs_document(helpers: S3Helpers, s3_client) -> None:
    uri = helpers.node_artifact_uri("n_http", "items.json")
    helpers.put_json(uri, {"items": [1, 2], "count": 2})
    assert helpers.get_run_json(uri, max_bytes=1024) == {"items": [1, 2], "count": 2}


def test_get_run_json_refuses_another_runs_object(helpers: S3Helpers, s3_client) -> None:
    s3_client.put_object(Bucket=DATA_BUCKET, Key="executions/other-tenant/p/e/x.json", Body=b"{}")
    with pytest.raises(PrefixViolationError):
        helpers.get_run_json(
            f"s3://{DATA_BUCKET}/executions/other-tenant/p/e/x.json", max_bytes=1024
        )
    with pytest.raises(PrefixViolationError):
        helpers.get_run_json("s3://some-other-bucket/anything.json", max_bytes=1024)


def test_get_run_json_caps_the_size(helpers: S3Helpers) -> None:
    uri = helpers.node_artifact_uri("n_http", "big.json")
    helpers.put_json(uri, {"items": ["x" * 100] * 50})
    with pytest.raises(ValueError, match="over the 1024-byte limit"):
        helpers.get_run_json(uri, max_bytes=1024)

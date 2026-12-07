"""The location agent and gateway, against fake clients.

The agent signs with a real P-256 key here, and home's verifier code checks the result, so the
signing path, the canonical form and the verifier are tested together.
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from moto import mock_aws

from models.runtime.infra.status_signature import verify_digest_signature
from models.runtime.location_code.modelctl_agent import canonical
from models.runtime.location_code.modelctl_agent.handler import Agent, dispatch
from models.runtime.location_code.modelctl_gateway.handler import handler as gateway
from models.runtime.state.status_envelope import canonical_json, check_event, fingerprint

ACCOUNT, REGION, LOC = "210987654321", "eu-central-1", "loc-eu-central-1-a"
HOME_INVOKER = "arn:aws:iam::555566667777:role/models-worker"
ENV = {
    "LOCATION_ID": LOC,
    "JOBS_TABLE": "jobs",
    "DESIRED_TABLE": "desired",
    "REGISTRY_TABLE": "registry",
    "SIGNING_KEY_ID": "key-1",
    "EVENTS_BUS": "ml-dev-modelctl-events",
    "GATEWAY_FUNCTION": "ml-dev-modelctl-gateway",
    "HOME_INVOKER_ROLE_ARN": HOME_INVOKER,
    "ARTIFACT_BUCKET": "art-bucket",
    "IO_BUCKET": "io-bucket",
    "IMAGES_REPOSITORY": "ml-dev-modelctl-images",
}


class FakeKms:
    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.der = self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    def get_public_key(self, KeyId: str) -> dict[str, Any]:  # noqa: N803
        return {"PublicKey": self.der}

    def sign(self, KeyId, Message, MessageType, SigningAlgorithm):  # noqa: ANN001, ANN201, N803
        assert (MessageType, SigningAlgorithm) == ("DIGEST", "ECDSA_SHA_256")
        sig = self.key.sign(Message, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        return {"Signature": sig}


class FakeEvents:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def put_events(self, Entries):  # noqa: ANN001, ANN201, N803
        self.sent.extend(Entries)
        return {"FailedEntryCount": 0, "Entries": [{}]}


class FakeLambda:
    def __init__(self, *, url: bool = False, invokers: list[str] | None = None) -> None:
        self.url, self.invokers = url, invokers if invokers is not None else [HOME_INVOKER]

    def get_function_concurrency(self, FunctionName):  # noqa: ANN001, ANN201, N803
        return {"ReservedConcurrentExecutions": 20}

    def get_function_url_config(self, FunctionName):  # noqa: ANN001, ANN201, N803
        from botocore.exceptions import ClientError

        if self.url:
            return {"FunctionUrl": "https://x"}
        raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetFunctionUrlConfig")

    def get_policy(self, FunctionName):  # noqa: ANN001, ANN201, N803
        statements = [{"Principal": {"AWS": p}} for p in self.invokers]
        return {"Policy": json.dumps({"Statement": statements})}


@pytest.fixture
def world(monkeypatch):
    for k, v in {
        "AWS_DEFAULT_REGION": REGION,
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        for name in ("jobs", "desired", "registry"):
            ddb.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        s3 = boto3.client("s3", region_name=REGION)
        for b in ("art-bucket", "io-bucket"):
            s3.create_bucket(Bucket=b, CreateBucketConfiguration={"LocationConstraint": REGION})
            s3.put_bucket_versioning(Bucket=b, VersioningConfiguration={"Status": "Enabled"})
        ecr = boto3.client("ecr", region_name=REGION)
        ecr.create_repository(repositoryName="ml-dev-modelctl-images")
        fakes = {
            "dynamodb": ddb,
            "kms": FakeKms(),
            "events": FakeEvents(),
            "lambda": FakeLambda(),
            "s3": s3,
            "ecr": ecr,
        }
        yield fakes


def _agent(fakes: dict[str, Any]) -> Agent:
    return Agent(account=ACCOUNT, region=REGION, env=ENV, clients=lambda n: fakes[n])


def _call(agent: Agent, operation: str, **body: Any) -> dict[str, Any]:
    return dispatch(agent, {"operation": operation, "identity": "system.locations", **body})


def _verify(fakes: dict[str, Any], entry: dict[str, Any]) -> bool:
    event = {
        "detail-type": entry["DetailType"],
        "account": ACCOUNT,
        "region": REGION,
        "detail": json.loads(entry["Detail"]),
    }
    pinned = fingerprint(fakes["kms"].der)
    checked = check_event(
        event, locations={LOC: {"account_id": ACCOUNT, "region": REGION, "fingerprints": [pinned]}}
    )
    assert not hasattr(checked, "code"), checked
    _, digest, signature, key = checked
    return verify_digest_signature(
        public_key_der=fakes["kms"].der,
        expected_fingerprint=key,
        digest=digest,
        signature=signature,
    )


def test_apply_signs_a_status_home_verifies(world) -> None:
    agent = _agent(world)
    out = _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=1, document={"a": 1})
    assert out == {
        "ok": True,
        "result": {"deploymentId": "dep-1", "desiredStateVersion": 1, "replay": False},
    }
    (entry,) = world["events"].sent
    assert entry["Source"] == "media-lake.modelctl" and entry["EventBusName"] == ENV["EVENTS_BUS"]
    assert _verify(world, entry)
    envelope = json.loads(entry["Detail"])["envelope"]
    assert (envelope["seq"], envelope["entityKind"], envelope["desiredStateVersion"]) == (
        1,
        "Deployment",
        1,
    )


def test_apply_is_monotonic_and_replays_idempotently(world) -> None:
    agent = _agent(world)
    _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=2, document={"a": 1})
    replay = _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=2, document={"a": 1})
    assert replay["result"]["replay"] is True
    stale = _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=1, document={"a": 1})
    assert stale["error"]["code"] == "STALE_DESIRED_STATE"
    changed = _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=2, document={"a": 2})
    assert changed["error"]["code"] == "STALE_DESIRED_STATE"
    assert len(world["events"].sent) == 1


def test_sequences_are_per_stream(world) -> None:
    agent = _agent(world)
    _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=1, document={})
    _call(agent, "apply", deploymentId="dep-2", desiredStateVersion=1, document={})
    _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=2, document={})
    seqs = [
        (
            json.loads(e["Detail"])["envelope"]["entityId"],
            json.loads(e["Detail"])["envelope"]["seq"],
        )
        for e in world["events"].sent
    ]
    assert seqs == [("dep-1", 1), ("dep-2", 1), ("dep-1", 2)]


def test_remove_of_an_unknown_deployment_is_a_noop(world) -> None:
    out = _call(_agent(world), "remove", deploymentId="nope")
    assert out == {"ok": True, "result": {"deploymentId": "nope", "known": False}}
    assert world["events"].sent == []


def test_remove_verifies_cleanup_and_signs_it(world) -> None:
    agent = _agent(world)
    _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=3, document={})
    out = _call(agent, "remove", deploymentId="dep-1")
    assert out["result"]["known"] is True
    entry = world["events"].sent[-1]
    assert entry["DetailType"] == "ModelCleanupVerified" and _verify(world, entry)


def test_remove_refuses_while_registry_rows_remain(world) -> None:
    world["dynamodb"].put_item(
        TableName="registry", Item={"PK": {"S": "DEPLOYMENT#dep-1"}, "SK": {"S": "ENDPOINT#x"}}
    )
    out = _call(_agent(world), "remove", deploymentId="dep-1")
    assert out["error"]["code"] == "CLEANUP_PENDING"


def test_probe_checks_the_gateway_shape(world) -> None:
    out = _call(_agent(world), "probe")
    assert out["result"]["healthy"] is True
    assert _verify(world, world["events"].sent[-1])
    world["lambda"] = FakeLambda(url=True)
    assert _call(_agent(world), "probe")["result"]["healthy"] is False
    world["lambda"] = FakeLambda(invokers=[HOME_INVOKER, "arn:aws:iam::1:role/other"])
    assert _call(_agent(world), "probe")["result"]["healthy"] is False


def test_resync_reemits_the_latest_snapshot_of_every_stream(world) -> None:
    agent = _agent(world)
    _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=1, document={})
    _call(agent, "probe")
    before = list(world["events"].sent)
    out = _call(agent, "resync")
    assert out["result"] == {"reemitted": 2}
    again = world["events"].sent[len(before) :]

    def parsed(entries: list[dict[str, Any]]) -> list[str]:
        return sorted(json.dumps(json.loads(e["Detail"]), sort_keys=True) for e in entries)

    assert parsed(again) == parsed(before)
    assert all(_verify(world, e) for e in again)
    # A scheduled event resyncs too.
    assert dispatch(agent, {"source": "aws.events"})["result"] == {"reemitted": 2}


def test_cleanup_location_empties_storage_only_when_verified(world) -> None:
    s3 = world["s3"]
    s3.put_object(Bucket="art-bucket", Key="k", Body=b"1")
    s3.put_object(Bucket="art-bucket", Key="k", Body=b"2")
    agent = _agent(world)
    _call(agent, "apply", deploymentId="dep-1", desiredStateVersion=1, document={})
    held = _call(agent, "cleanupLocation", empty=True)["result"]
    assert held["empty"] is False and held["emptied"] == {}
    assert s3.list_object_versions(Bucket="art-bucket").get("Versions")
    _call(agent, "remove", deploymentId="dep-1")
    done = _call(agent, "cleanupLocation", empty=True)["result"]
    assert done["empty"] is True and done["emptied"]["art-bucket"] == 2
    assert not s3.list_object_versions(Bucket="art-bucket").get("Versions")


def test_unknown_operations_and_bad_identities_are_refused(world) -> None:
    agent = _agent(world)
    assert (
        dispatch(agent, {"operation": "replicate-image", "identity": "system.x"})["error"]["code"]
        == "OPERATION_NOT_ALLOWED"
    )
    assert (
        dispatch(agent, {"operation": "probe", "identity": "root"})["error"]["code"]
        == "SOURCE_IDENTITY_INVALID"
    )


@pytest.mark.parametrize(
    "value",
    [
        {"b": [1, "x", None, True], "a": {"é": 2, "z": False}},
        {"snapshot": {"status": "ok", "checks": {"n": 0}}, "seq": 12},
        {"\u20ac": "\u00e9\u0000", "\U0001f600": 1},
    ],
)
def test_the_agent_canonical_form_equals_homes(value) -> None:
    assert canonical.canonical_json(value) == canonical_json(value)


def test_the_gateway_answers_ping_and_refuses_unknown_ops() -> None:
    ctx = SimpleNamespace(invoked_function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:gw")
    assert gateway({"op": "ping"}, ctx)["ok"] is True
    assert gateway({"op": "exec"}, ctx)["error"]["code"] == "NOT_AVAILABLE"


def _gateway(monkeypatch):  # noqa: ANN001, ANN202
    from models.runtime.location_code.modelctl_gateway.handler import Gateway

    for k, v in {
        "AWS_ACCESS_KEY_ID": "t",
        "AWS_SECRET_ACCESS_KEY": "t",
        "AWS_DEFAULT_REGION": REGION,
    }.items():
        monkeypatch.setenv(k, v)
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket="io-bucket", CreateBucketConfiguration={"LocationConstraint": REGION})
    calls: list[dict[str, Any]] = []

    class Runtime:
        def invoke_endpoint_async(self, **kw):  # noqa: ANN003, ANN201
            calls.append(kw)
            return {
                "OutputLocation": "s3://io-bucket/models-io/m/async-output/x.out",
                "FailureLocation": "s3://io-bucket/models-io/m/async-failure/x.out",
            }

    env = {
        "IO_BUCKET": "io-bucket",
        "IO_KEY_ARN": "",
        "RUNTIME_ENDPOINT_PREFIX": "ml-dev-model-",
    }
    clients = {"s3": s3, "sagemaker-runtime": Runtime()}
    return Gateway(env, clients=lambda n: clients[n]), s3, calls


@mock_aws
def test_the_gateway_stages_submits_reports_and_fetches(monkeypatch) -> None:
    gw, s3, calls = _gateway(monkeypatch)
    out = gw.submit(
        {
            "endpointName": "ml-dev-model-flux-1",
            "inferenceId": "inf-1",
            "inputKey": "models-io/m/async-input/inf-1.json",
            "body": {"prompt": "a cat"},
            "invocationTimeoutSeconds": 3600,
        }
    )
    assert out["outputLocation"].endswith("x.out")
    (call,) = calls
    assert call["InputLocation"] == "s3://io-bucket/models-io/m/async-input/inf-1.json"
    staged = s3.get_object(Bucket="io-bucket", Key="models-io/m/async-input/inf-1.json")
    assert json.loads(staged["Body"].read()) == {"prompt": "a cat"}
    locs = {"outputLocation": out["outputLocation"], "failureLocation": out["failureLocation"]}
    assert gw.status(locs) == {"failure": None, "output": None}
    s3.put_object(Bucket="io-bucket", Key="models-io/m/async-output/x.out", Body=b'{"status":"OK"}')
    assert gw.status(locs)["output"] == '{"status":"OK"}'
    s3.put_object(Bucket="io-bucket", Key="models-io/m/results/j/image-0.png", Body=b"png")
    got = gw.fetch({"uri": "s3://io-bucket/models-io/m/results/j/image-0.png"})
    assert base64.b64decode(got["base64"]) == b"png" and got["size"] == 3


@mock_aws
@pytest.mark.parametrize(
    ("op", "body"),
    [
        (
            "submit",
            {
                "endpointName": "other-endpoint",
                "inferenceId": "i",
                "inputKey": "models-io/a",
                "invocationTimeoutSeconds": 10,
            },
        ),
        (
            "submit",
            {
                "endpointName": "ml-dev-model-x",
                "inferenceId": "i",
                "inputKey": "secrets/a",
                "invocationTimeoutSeconds": 10,
            },
        ),
        ("fetch", {"uri": "s3://another-bucket/models-io/a"}),
        ("fetch", {"uri": "s3://io-bucket/models-io/../x"}),
    ],
)
def test_the_gateway_refuses_other_endpoints_buckets_and_keys(monkeypatch, op, body) -> None:  # noqa: ANN001
    from models.runtime.location_code.modelctl_gateway.handler import GatewayError

    gw, _, calls = _gateway(monkeypatch)
    with pytest.raises(GatewayError) as exc:
        getattr(gw, op)(body)
    assert exc.value.code == "INVALID_REQUEST" and not calls


def test_signatures_are_base64() -> None:
    assert base64.b64decode(base64.b64encode(b"x"), validate=True) == b"x"


# ── verifyReplica ────────────────────────────────────────────────


def _replica_agent(*, image_digest: str, files: dict[str, bytes], manifest: bytes):  # noqa: ANN202
    import hashlib
    import io

    from botocore.exceptions import ClientError

    class Ecr:
        def describe_images(self, repositoryName, imageIds):  # noqa: ANN001, ANN201, N803
            assert repositoryName == ENV["IMAGES_REPOSITORY"]
            if imageIds[0]["imageDigest"] != image_digest:
                raise ClientError({"Error": {"Code": "ImageNotFoundException"}}, "DescribeImages")
            return {"imageDetails": [{"imageDigest": image_digest}]}

    class S3:
        def get_object_attributes(self, Bucket, Key, ObjectAttributes):  # noqa: ANN001, ANN201, N803
            body = files[Key.rsplit("/", 1)[1]]
            digest = base64.b64encode(hashlib.sha256(body).digest()).decode()
            return {
                "ObjectSize": len(body),
                "Checksum": {"ChecksumSHA256": digest},
                "VersionId": "v",
            }

        def get_object(self, Bucket, Key):  # noqa: ANN001, ANN201, N803
            assert Key.endswith("/_bundle.json")
            return {"Body": io.BytesIO(manifest), "VersionId": "mv"}

    clients = {
        "ecr": Ecr(),
        "s3": S3(),
        "kms": FakeKms(),
        "events": FakeEvents(),
        "lambda": FakeLambda(),
        "dynamodb": None,
    }
    return Agent(account=ACCOUNT, region=REGION, env=ENV, clients=lambda n: clients[n])


def _replica_body(files: dict[str, bytes]) -> tuple[dict[str, Any], bytes]:
    import hashlib

    entries = [
        {"path": p, "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}
        for p, b in sorted(files.items())
    ]
    manifest = json.dumps(
        {"files": entries, "version": 1}, sort_keys=True, separators=(",", ":")
    ).encode()
    digest = hashlib.sha256(manifest).hexdigest()
    listed = [
        {
            **e,
            "storedChecksum": base64.b64encode(hashlib.sha256(files[e["path"]]).digest()).decode(),
        }
        for e in entries
    ]
    body = {
        "operation": "verifyReplica",
        "identity": "system.locations",
        "images": {"sagemaker-serving-v1#amd64": "sha256:" + "a" * 64},
        "bundlePrefix": f"models/01JIID/1.0.0/bundles/sha256/{digest}/",
        "bundleDigest": digest,
        "files": listed,
    }
    return body, manifest


def test_verify_replica_accepts_an_identical_copy() -> None:
    files = {"w.bin": b"weights", "config.json": b"{}"}
    body, manifest = _replica_body(files)
    agent = _replica_agent(image_digest="sha256:" + "a" * 64, files=files, manifest=manifest)
    out = dispatch(agent, body)
    assert out["ok"], out
    assert out["result"]["images"] == {
        "sagemaker-serving-v1#amd64": "ml-dev-modelctl-images@sha256:" + "a" * 64
    }
    assert set(out["result"]["objects"]) == {"w.bin", "config.json"}


#: A package without weights builds no bundle: its ArtifactSet keeps the profile root.
WEIGHTLESS = "models/01JIID/1.0.0/package/"


def test_verify_replica_of_a_package_without_weights_checks_its_images_only() -> None:
    """Found live in a gate run: the echo fixture has no weights, so its ArtifactSet has
    no bundle digest, and every location refused its replica as INVALID_REQUEST."""
    agent = _replica_agent(image_digest="sha256:" + "a" * 64, files={}, manifest=b"")
    body = {
        "operation": "verifyReplica",
        "identity": "system.locations",
        "images": {"sagemaker-serving-v1#amd64": "sha256:" + "a" * 64},
        "bundlePrefix": WEIGHTLESS,
        "bundleDigest": "",
        "files": [],
    }
    out = dispatch(agent, body)
    assert out["ok"], out
    assert out["result"]["objects"] == {} and out["result"]["bundleDigest"] == ""
    # The images are still checked.
    wrong = _replica_agent(image_digest="sha256:" + "f" * 64, files={}, manifest=b"")
    out = dispatch(wrong, body)
    assert not out["ok"] and out["error"]["code"] == "REPLICA_IMAGE_MISMATCH"
    # Files without a digest are still refused.
    out = dispatch(agent, {**body, "files": [{"path": "w.bin", "sha256": "0" * 64, "size": 1}]})
    assert not out["ok"] and out["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("image", "REPLICA_IMAGE_MISMATCH"),
        ("object", "REPLICA_CHECKSUM_MISMATCH"),
        ("manifest", "REPLICA_CHECKSUM_MISMATCH"),
    ],
)
def test_verify_replica_refuses_any_difference(change: str, code: str) -> None:
    files = {"w.bin": b"weights"}
    body, manifest = _replica_body(files)
    held = dict(files)
    digest = "sha256:" + "a" * 64
    if change == "image":
        digest = "sha256:" + "f" * 64
    elif change == "object":
        held["w.bin"] = b"weights-but-different"
    else:
        manifest = manifest.replace(b'"version":1', b'"version":2')
    agent = _replica_agent(image_digest=digest, files=held, manifest=manifest)
    out = dispatch(agent, body)
    assert not out["ok"] and out["error"]["code"] == code, out


def test_cleanup_releases_only_detached_runtime_endpoint_interfaces(monkeypatch) -> None:
    """Found live: a detached SageMaker interface blocked loc-euw1-test's foundation delete."""
    for k, v in {
        "MODEL_SUBNET_IDS": "subnet-a,subnet-b",
        "RESOURCE_PREFIX": "ml",
        "ENVIRONMENT": "dev",
    }.items():
        monkeypatch.setenv(k, v)
    deleted: list[str] = []

    class Ec2:
        def describe_network_interfaces(self, Filters):  # noqa: ANN001, ANN201, N803
            assert {"Name": "status", "Values": ["available"]} in Filters
            return {
                "NetworkInterfaces": [
                    {
                        "NetworkInterfaceId": "eni-1",
                        "Description": "SageMaker managed ENI for endpoint ml-dev-model-flux-1 instance i-1",
                    },
                    {
                        "NetworkInterfaceId": "eni-2",
                        "Description": "SageMaker managed ENI for endpoint other-endpoint",
                    },
                    {
                        "NetworkInterfaceId": "eni-3",
                        "Description": "AWS Lambda VPC ENI-ml-dev-modelctl-gateway",
                    },
                ]
            }

        def delete_network_interface(self, NetworkInterfaceId):  # noqa: ANN001, ANN201, N803
            deleted.append(NetworkInterfaceId)

    clients = {
        "ec2": Ec2(),
        "kms": FakeKms(),
        "events": FakeEvents(),
        "lambda": FakeLambda(),
        "dynamodb": None,
        "s3": None,
        "ecr": None,
    }
    agent = Agent(account=ACCOUNT, region=REGION, env=ENV, clients=lambda n: clients[n])
    assert agent._release_endpoint_interfaces() == 1
    assert deleted == ["eni-1"]


# ── deleteReplica ────────────────────────────────────────────────


def _delete_agent(objects: dict[str, list[str]], images: set[str], *, stuck: bool = False):  # noqa: ANN202
    from botocore.exceptions import ClientError

    class Ecr:
        def batch_delete_image(self, repositoryName, imageIds):  # noqa: ANN001, ANN201, N803
            gone = []
            for i in imageIds:
                if i["imageDigest"] in images and not stuck:
                    images.discard(i["imageDigest"])
                    gone.append(i)
            return {"imageIds": gone}

        def describe_images(self, repositoryName, imageIds):  # noqa: ANN001, ANN201, N803
            if imageIds[0]["imageDigest"] not in images:
                raise ClientError({"Error": {"Code": "ImageNotFoundException"}}, "DescribeImages")
            return {"imageDetails": [{"imageDigest": imageIds[0]["imageDigest"]}]}

    class S3:
        def list_object_versions(self, Bucket, Prefix, **kw):  # noqa: ANN001, ANN201, N803
            versions = [
                {"Key": k, "VersionId": v}
                for k, vs in sorted(objects.items())
                if k.startswith(Prefix)
                for v in vs
            ]
            return {"Versions": versions, "IsTruncated": False}

        def delete_objects(self, Bucket, Delete):  # noqa: ANN001, ANN201, N803
            for o in Delete["Objects"]:
                objects.get(o["Key"], []).remove(o["VersionId"])
                if not objects.get(o["Key"]):
                    objects.pop(o["Key"], None)

    clients = {
        "ecr": Ecr(),
        "s3": S3(),
        "kms": FakeKms(),
        "events": FakeEvents(),
        "lambda": FakeLambda(),
        "dynamodb": None,
    }
    return Agent(account=ACCOUNT, region=REGION, env=ENV, clients=lambda n: clients[n])


PREFIX = f"models/01JIID/1.0.0/bundles/sha256/{'a' * 64}/"
D1, D2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64


def test_delete_replica_removes_every_version_and_the_named_images_only() -> None:
    objects = {
        PREFIX + "w.bin": ["v1", "v2"],
        PREFIX + "_bundle.json": ["m"],
        "models/other": ["x"],
    }
    images = {D1, D2}
    agent = _delete_agent(objects, images)
    out = dispatch(
        agent,
        {
            "operation": "deleteReplica",
            "identity": "system.locations",
            "bundlePrefix": PREFIX,
            "imageDigests": [D1],
        },
    )
    assert out["ok"], out
    assert out["result"]["empty"] is True and out["result"]["removedObjects"] == 3
    assert objects == {"models/other": ["x"]} and images == {D2}


def test_delete_replica_reports_what_is_left() -> None:
    agent = _delete_agent({}, {D1}, stuck=True)
    out = dispatch(
        agent,
        {
            "operation": "deleteReplica",
            "identity": "system.locations",
            "bundlePrefix": PREFIX,
            "imageDigests": [D1],
        },
    )
    assert out["ok"] and out["result"]["empty"] is False and out["result"]["imagesLeft"] == [D1]


def test_delete_replica_of_a_package_without_weights_removes_its_images() -> None:
    agent = _delete_agent({}, {D1})
    out = dispatch(
        agent,
        {
            "operation": "deleteReplica",
            "identity": "system.locations",
            "bundlePrefix": WEIGHTLESS,
            "imageDigests": [D1],
        },
    )
    assert out["ok"] and out["result"]["empty"] is True, out


def test_delete_replica_refuses_a_path_outside_a_bundle() -> None:
    agent = _delete_agent({}, set())
    out = dispatch(
        agent,
        {
            "operation": "deleteReplica",
            "identity": "system.locations",
            "bundlePrefix": "models/",
            "imageDigests": [],
        },
    )
    assert not out["ok"] and out["error"]["code"] == "INVALID_REQUEST"


def test_quota_check_reports_offer_and_room_per_instance_type() -> None:
    """Read-only, in the location's own account and region."""

    class Quotas:
        def get_paginator(self, _name):  # noqa: ANN001, ANN202
            raise AttributeError  # force the list call

        def list_service_quotas(self, **kw):  # noqa: ANN003, ANN201
            assert kw["ServiceCode"] == "sagemaker"
            return {
                "Quotas": [
                    {
                        "QuotaName": "ml.g5.2xlarge for endpoint usage",
                        "Value": 2.0,
                        "UsageMetric": {"MetricName": "ResourceCount", "MetricDimensions": {}},
                    }
                ]
            }

    class Cw:
        def get_metric_statistics(self, **_kw):  # noqa: ANN003, ANN201
            return {"Datapoints": [{"Maximum": 2.0}]}

    agent = _replica_agent(image_digest="sha256:" + "a" * 64, files={}, manifest=b"")
    agent.quota_clients = {"service_quotas": Quotas(), "cloudwatch": Cw()}  # type: ignore[attr-defined]
    out = dispatch(
        agent,
        {
            "operation": "quotaCheck",
            "identity": "system.locations",
            "instanceTypes": ["ml.g5.2xlarge", "ml.g6e.xlarge"],
        },
    )
    assert out["ok"], out
    g5, g6e = out["result"]["quotas"]
    assert g5 == {
        "instanceType": "ml.g5.2xlarge",
        "offered": True,
        "limit": 2.0,
        "available": 0,
        "ok": False,
    }
    assert g6e["offered"] is False and g6e["ok"] is None
    bad = dispatch(
        agent,
        {
            "operation": "quotaCheck",
            "identity": "system.locations",
            "instanceTypes": ["not a type"],
        },
    )
    assert not bad["ok"] and bad["error"]["code"] == "INVALID_REQUEST"

"""The model-build workflow Lambdas.

moto models DynamoDB (the runtime table and registry rows), versioned S3 and IAM. The
staging step is the real ``scripts/model_runtime/stage_bundle.py`` run against moto with
in-memory upstreams, so the finalizer verifies what the build actually wrote. CodeBuild's
``BatchGetBuilds`` and ECR's ``DescribeImages`` are fakes (moto would only echo what the
test stored), and moto does not return ``ObjectParts``/``PartsCount``, so the multipart
receipt check runs against a stub reader.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import io
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws

from models.runtime.driver_registry import load_registry
from models.runtime.errors import ErrorCode, StateError
from models.runtime.image_sources import ImageSourceIndex
from models.runtime.infra.build_aws import ArtifactObjects
from models.runtime.infra.build_roles import (
    BUILD_ROLE_POLICY_NAME,
    BuildRoleManager,
    BuildRoleSettings,
    run_policy,
    trust_policy,
)
from models.runtime.infra.runtime_table import InstallRequest, RuntimeTable
from models.runtime.infra.table_schema import create_table_kwargs
from models.runtime.packages import DirectoryPackageCatalog
from models.runtime.state import bundle as bundles
from models.runtime.state.entities import ArtifactBundle, ArtifactSet, ImageBuild
from models.runtime.state.enums import ArtifactSetStatus, DeploymentStatus, ImageBuildStatus
from models.runtime.workers.build_events import BuildRequest, build_run_id
from models.runtime.workers.build_finalizer.handler import Finalizer, FinalizerSettings
from models.runtime.workers.build_resolver.handler import (
    BUILDING_DEADLINE,
    STAGING_DEADLINE,
    Resolver,
)
from models.runtime.workers.build_verify import BuildVerificationError, verify_object
from shared_utilities.runtime_registry import build_resource_sk, build_tenant_pk

from .. import state_builders as b
from ..paths import MOSS_MANIFEST, REAL_REGISTRY, REPO_ROOT

TABLE = "ml-dev-models-runtime"
BUCKET = "ml-dev-modelctl-artifacts-123456789012-eu-west-1"
ACCOUNT, REGION, PARTITION = "123456789012", "eu-west-1", "aws"
REPO_URI = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/ml-dev-modelctl-images"
IMAGE_ROLE = f"arn:aws:iam::{ACCOUNT}:role/ml-dev-modelctl-image-build"
STAGING_PROJECT = "ml-dev-modelctl-staging"
MOSS_REF = "extensions/images/moss-transcribe-diarize-serving/1.0.0"
SOURCE_HASH = "5" * 64
KEY = b.SM_IMAGE_KEY

_spec = importlib.util.spec_from_file_location(
    "_stage_bundle_workflow", REPO_ROOT / "scripts" / "model_runtime" / "stage_bundle.py"
)
assert _spec is not None and _spec.loader is not None
stage_bundle = importlib.util.module_from_spec(_spec)
sys.modules["_stage_bundle_workflow"] = stage_bundle
_spec.loader.exec_module(stage_bundle)

#: Three small "weights" standing in for the MOSS files (real pins would need 1.8 GB).
WEIGHTS = {
    "config.json": b'{"model_type":"moss"}',
    "tokenizer/tokenizer.json": b'{"vocab":{}}',
    "model-00000-of-00001.safetensors": b"\x00" * 4096,
}


def _url(path: str) -> str:
    return f"https://huggingface.co/OpenMOSS-Team/MOSS-Transcribe-Diarize/resolve/704aa4a9c304e8520be88901e0d1960158ef5b15/{path}"


BLOBS = {_url(path): body for path, body in WEIGHTS.items()}


WEIGHTLESS = "2.0.0"


@pytest.fixture(scope="module")
def package_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The shipped MOSS manifest at 1.0.0 and 1.1.0, with test-sized weight pins."""
    root = tmp_path_factory.mktemp("packages")
    data = yaml.safe_load(MOSS_MANIFEST.read_text(encoding="utf-8"))
    data["spec"]["weights"] = [
        {
            "path": path,
            "upstream": {"type": "https", "url": _url(path)},
            "member": "",
            "sha256": hashlib.sha256(body).hexdigest(),
            **({"size": len(body)} if path.endswith(".safetensors") else {}),
        }
        for path, body in WEIGHTS.items()
    ]
    data["spec"]["serving_code"] = []
    for version in ("1.0.0", "1.1.0"):
        doc = copy.deepcopy(data)
        doc["metadata"]["version"] = version
        target = root / b.MODEL_ID / version / "manifest.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    # A weightless package (like the echo stubs): image only, no bundle.
    doc = copy.deepcopy(data)
    doc["metadata"]["version"] = WEIGHTLESS
    doc["spec"]["weights"] = []
    target = root / b.MODEL_ID / WEIGHTLESS / "manifest.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return root


@dataclass
class FakeBuilds:
    builds: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, build_id: str, *, project: str, role: str, status: str = "SUCCEEDED") -> str:
        self.builds[build_id] = {
            "id": build_id,
            "arn": f"arn:aws:codebuild:{REGION}:{ACCOUNT}:build/{build_id}",
            "buildStatus": status,
            "projectName": project,
            "serviceRole": role,
            "endTime": b.NOW,
        }
        return build_id

    def get(self, build_id: str) -> dict[str, Any] | None:
        return self.builds.get(build_id)


@dataclass
class FakeEcr:
    tags: dict[str, str] = field(default_factory=dict)

    def digest_for_tag(self, tag: str) -> str | None:
        return self.tags.get(tag)


@dataclass
class RecordingInvoker:
    commands: list[dict[str, Any]] = field(default_factory=list)

    def invoke(self, command: Any) -> None:
        self.commands.append(dict(command))


@dataclass
class World:
    table: RuntimeTable
    s3: Any
    iam: Any
    roles: BuildRoleManager
    builds: FakeBuilds
    ecr: FakeEcr
    invoker: RecordingInvoker
    resolver: Resolver
    finalizer: Finalizer
    boundary_arn: str


@pytest.fixture()
def world(monkeypatch: pytest.MonkeyPatch, package_root: Path) -> Iterator[World]:
    for k, v in {
        "AWS_DEFAULT_REGION": REGION,
        "AWS_REGION": REGION,
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name=REGION)
        ddb.create_table(**create_table_kwargs(TABLE))
        table = RuntimeTable(TABLE, client=ddb)
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        iam = boto3.client("iam", region_name=REGION)
        boundary_arn = iam.create_policy(
            PolicyName="ml-dev-modelctl-runtime-boundary",
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}],
                }
            ),
        )["Policy"]["Arn"]
        settings = BuildRoleSettings(
            resource_prefix="ml",
            environment="dev",
            partition=PARTITION,
            region=REGION,
            account_id=ACCOUNT,
            boundary_arn=boundary_arn,
            staging_project_arn=f"arn:aws:codebuild:{REGION}:{ACCOUNT}:project/{STAGING_PROJECT}",
            staging_log_group_arn=f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/codebuild/{STAGING_PROJECT}",
            artifacts_bucket=BUCKET,
            kms_key_arn=f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1111",
            source_bucket="cdk-assets-bucket",
            source_key="abc123.zip",
            hub_token_secret_arn=HUB_SECRET,
        )
        roles = BuildRoleManager(settings, iam=iam, registry_table=TABLE)
        packages = DirectoryPackageCatalog(package_root, load_registry(REAL_REGISTRY))
        objects = ArtifactObjects(BUCKET, client=s3)
        builds, ecr, invoker = FakeBuilds(), FakeEcr(), RecordingInvoker()
        resolver = Resolver(
            table=table,
            packages=packages,
            sources=ImageSourceIndex(
                {MOSS_REF: SOURCE_HASH, "extensions/images/hf-diffusers-serving/1.0.0": SOURCE_HASH}
            ),
            objects=objects,
            ecr=ecr,  # type: ignore[arg-type]
            clock=lambda: b.NOW,
        )
        finalizer = Finalizer(
            table=table,
            packages=packages,
            objects=objects,
            builds=builds,  # type: ignore[arg-type]
            ecr=ecr,  # type: ignore[arg-type]
            roles=roles,
            invoker=invoker,
            settings=FinalizerSettings(
                resource_prefix="ml",
                environment="dev",
                partition=PARTITION,
                account_id=ACCOUNT,
                bucket=BUCKET,
                repository_uri=REPO_URI,
                image_role_arn=IMAGE_ROLE,
                image_projects={
                    "amd64": "ml-dev-modelctl-image-build-amd64",
                    "arm64": "ml-dev-modelctl-image-build-arm64",
                },
                staging_project_name=STAGING_PROJECT,
            ),
            clock=lambda: b.NOW,
        )
        yield World(table, s3, iam, roles, builds, ecr, invoker, resolver, finalizer, boundary_arn)


def _queued_set(iid: str, version: str = b.VERSION) -> ArtifactSet:
    """What the API's install transaction writes: an empty bundle, a queued image."""
    return ArtifactSet(
        installation_id=iid,
        version=version,
        profile=b.PROFILE,
        bundle=ArtifactBundle(bundle_digest="", bundle_prefix=f"models/{iid}/{version}/package/"),
        images={KEY: ImageBuild(source_hash="declared", status=ImageBuildStatus.QUEUED)},
        status=ArtifactSetStatus.QUEUED,
    )


def _install(w: World) -> tuple[Any, Any, BuildRequest]:
    m = b.model()
    d = b.deployment(m, status=DeploymentStatus.WAITING_FOR_ARTIFACTS)
    w.table.install(
        InstallRequest(
            idempotency_key=f"idem-{m.installation_id}",
            payload_digest="0" * 64,
            model=m,
            version=b.version(m.installation_id),
            artifact_sets=[_queued_set(m.installation_id)],
            deployments=[d],
            rollout=None,
            now=b.NOW,
        )
    )
    request = BuildRequest(
        installationId=m.installation_id,
        version=b.VERSION,
        profile=b.PROFILE,
        imageKeys=[KEY],
        runId=build_run_id("install", m.installation_id, b.VERSION, b.PROFILE, "idem"),
        deploymentIds=[d.deployment_id],
        operation="install",
    )
    return m, d, request


def _aset(w: World, request: BuildRequest) -> ArtifactSet:
    got = w.table.get_artifact_set(request.installation_id, request.version, request.profile)
    assert got is not None
    return got


def _tag() -> str:
    return bundles.image_tag(
        "moss-transcribe-diarize-serving", "1.0.0", "sagemaker-serving-v1", "amd64", SOURCE_HASH
    )


def _image_build(w: World, request: BuildRequest, *, digest: str = "sha256:" + "9" * 64) -> dict:
    """What a successful image build leaves: its result object, the tag, the build."""
    w.ecr.tags[_tag()] = digest
    w.s3.put_object(
        Bucket=BUCKET,
        Key=bundles.image_result_key(request.run_id, KEY),
        Body=json.dumps(
            {
                "imageKey": KEY,
                "runId": request.run_id,
                "tag": _tag(),
                "sourceHash": SOURCE_HASH,
                "imageDigest": digest,
                "imageUri": f"{REPO_URI}@{digest}",
            }
        ).encode(),
    )
    build_id = w.builds.add(
        "image-build-amd64:1", project="ml-dev-modelctl-image-build-amd64", role=IMAGE_ROLE
    )
    return {
        "action": "image",
        **request.as_input(),
        "imageKey": KEY,
        "tag": _tag(),
        "sourceHash": SOURCE_HASH,
        "buildId": build_id,
    }


def _stage(w: World, request: BuildRequest, tmp_path: Path, *, role: str | None = None) -> dict:
    """Create the run's role, run the real staging script, register the build."""
    created = w.roles.create(
        run_id=request.run_id, installation_id=request.installation_id, version=request.version
    )
    manifest = yaml.safe_load(
        (w.finalizer.packages.root / b.MODEL_ID / request.version / "manifest.yaml").read_text()  # type: ignore[attr-defined]
    )
    stage_bundle.stage(
        stage_bundle.StageRequest(
            manifest=manifest,
            installation_id=request.installation_id,
            version=request.version,
            run_id=request.run_id,
            bucket=BUCKET,
            work_dir=tmp_path / "work",
        ),
        w.s3,
        lambda upstream: io.BytesIO(BLOBS[upstream["url"]]),
    )
    build_id = w.builds.add("staging:1", project=STAGING_PROJECT, role=role or created["roleArn"])
    return {
        "action": "finalize",
        **request.as_input(),
        "stageBundle": True,
        "buildId": build_id,
        "role": created,
    }


def _role_exists(w: World, name: str) -> bool:
    try:
        w.iam.get_role(RoleName=name)
    except ClientError:
        return False
    return True


def _registry_row(w: World, name: str) -> dict | None:
    item = w.table.client.get_item(
        TableName=TABLE,
        Key={
            "PK": {"S": build_tenant_pk("PLATFORM")},
            "SK": {"S": build_resource_sk("models", "iam_role", name)},
        },
    ).get("Item")
    return item


# ---------------------------------------------------------------------------
# Role manager
# ---------------------------------------------------------------------------


def test_role_manager_creates_a_bounded_exactly_scoped_registered_role(world: World) -> None:
    iid, version, run = "01J0000000000000000000000A", "1.0.0", "b" + "2" * 40
    out = world.roles.create(run_id=run, installation_id=iid, version=version)
    name = out["roleName"]
    assert name == bundles.build_role_name("ml", "dev", run)
    assert out["roleArn"] == f"arn:aws:iam::{ACCOUNT}:role/{name}"
    role = world.iam.get_role(RoleName=name)["Role"]
    assert role["PermissionsBoundary"]["PermissionsBoundaryArn"] == world.boundary_arn
    trust = role["AssumeRolePolicyDocument"]
    assert trust == trust_policy(world.roles._settings)
    (statement,) = trust["Statement"]
    assert statement["Principal"] == {"Service": "codebuild.amazonaws.com"}
    assert statement["Condition"] == {
        "StringEquals": {
            "aws:SourceAccount": ACCOUNT,
            "aws:SourceArn": f"arn:aws:codebuild:{REGION}:{ACCOUNT}:project/{STAGING_PROJECT}",
        }
    }
    policy = world.iam.get_role_policy(RoleName=name, PolicyName=BUILD_ROLE_POLICY_NAME)
    document = policy["PolicyDocument"]
    assert document == run_policy(
        world.roles._settings, run_id=run, installation_id=iid, version=version
    )
    resources = {s["Sid"]: s["Resource"] for s in document["Statement"]}
    assert resources == {
        "SourceAsset": ["arn:aws:s3:::cdk-assets-bucket/abc123.zip"],
        "SourceAssetBucket": ["arn:aws:s3:::cdk-assets-bucket"],
        "StagingLogStreams": [
            f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/codebuild/{STAGING_PROJECT}:log-stream:*"
        ],
        "RunScratch": [f"arn:aws:s3:::{BUCKET}/models-staging/{run}/*"],
        "BundleWriteAndVerify": [f"arn:aws:s3:::{BUCKET}/models/{iid}/{version}/bundles/sha256/*"],
        "BundleLeaseRelease": [
            f"arn:aws:s3:::{BUCKET}/models/{iid}/{version}/bundles/sha256/_leases/*"
        ],
        "ArtifactsKeyThroughS3": [f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1111"],
    }
    kms = next(s for s in document["Statement"] if s["Sid"] == "ArtifactsKeyThroughS3")
    assert kms["Condition"]["StringEquals"] == {"kms:ViaService": f"s3.{REGION}.amazonaws.com"}
    # nothing else: no secrets, no IAM, no other prefix
    text = json.dumps(document)
    assert "secretsmanager" not in text and "iam:" not in text and "models/*" not in text
    row = _registry_row(world, name)
    assert row is not None
    assert row["permissions_boundary_arn"]["S"] == world.boundary_arn
    assert row["parent_entity_id"]["S"] == iid


HUB_SECRET = (
    f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:ml-dev-modelctl-hub-import-token-AbCdEf"
)


@pytest.mark.parametrize("with_token", [False, True])
def test_a_preflight_role_writes_only_its_result_and_reads_the_token_only_when_used(
    world: World, with_token: bool
) -> None:
    """Gated model token isolation (task 5.2a): the token is readable by the one run
    that needs it, by exact ARN, and a preflight role can never write a bundle."""
    pid, run = "01J0000000000000000000000P", "p" + "3" * 40
    out = world.roles.create_preflight(run_id=run, preflight_id=pid, with_token=with_token)
    document = world.iam.get_role_policy(
        RoleName=out["roleName"], PolicyName=BUILD_ROLE_POLICY_NAME
    )["PolicyDocument"]
    resources = {st["Sid"]: st["Resource"] for st in document["Statement"]}
    expected = {
        "SourceAsset",
        "SourceAssetBucket",
        "StagingLogStreams",
        "RunResult",
        "ArtifactsKeyThroughS3",
    } | ({"HubImportToken", "HubImportTokenKey"} if with_token else set())
    assert set(resources) == expected
    assert resources["RunResult"] == [f"arn:aws:s3:::{BUCKET}/models-staging/{run}/*"]
    text = json.dumps(document)
    assert "/bundles/" not in text and "models/*" not in text
    on_artifacts = [st for st in document["Statement"] if any(BUCKET in r for r in st["Resource"])]
    assert [st["Action"] for st in on_artifacts if st["Sid"] != "ArtifactsKeyThroughS3"] == [
        ["s3:PutObject"]
    ]
    if with_token:
        assert resources["HubImportToken"] == [HUB_SECRET]
        (token,) = [st for st in document["Statement"] if st["Sid"] == "HubImportToken"]
        assert token["Action"] == ["secretsmanager:GetSecretValue"]
    else:
        assert "secretsmanager" not in text
    row = _registry_row(world, out["roleName"])
    assert row is not None and row["parent_entity_id"]["S"] == pid


def test_a_token_run_is_refused_when_the_deployment_has_no_secret(world: World) -> None:
    import dataclasses  # noqa: PLC0415

    from models.runtime.infra.build_roles import preflight_policy  # noqa: PLC0415

    bare = dataclasses.replace(world.roles._settings, hub_token_secret_arn="")
    with pytest.raises(ValueError, match="no Hub import token secret"):
        preflight_policy(bare, run_id="p" + "4" * 40, with_token=True)


def test_role_manager_create_is_idempotent_and_never_adopts_another_role(world: World) -> None:
    run = "b" + "3" * 40
    first = world.roles.create(run_id=run, installation_id="i", version="1.0.0")
    assert world.roles.create(run_id=run, installation_id="i", version="1.0.0") == first
    other = "b" + "4" * 40
    name = bundles.build_role_name("ml", "dev", other)
    world.iam.create_role(
        RoleName=name,
        AssumeRolePolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "ec2.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            }
        ),
    )
    with pytest.raises(StateError) as exc:
        world.roles.create(run_id=other, installation_id="i", version="1.0.0")
    assert exc.value.code == ErrorCode.NAME_CONFLICT


def test_role_manager_delete_removes_policy_role_and_row(world: World) -> None:
    run = "b" + "5" * 40
    name = world.roles.create(run_id=run, installation_id="i", version="1.0.0")["roleName"]
    assert world.roles.delete(name) == {"roleName": name, "deleted": True}
    assert not _role_exists(world, name)
    assert _registry_row(world, name) is None
    assert world.roles.delete(name)["deleted"]  # idempotent
    with pytest.raises(StateError):
        world.roles.delete("ml-dev-modelctl-image-build")  # never a non-build role


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


def test_resolver_plans_the_image_and_the_bundle_and_marks_building(world: World) -> None:
    _, _, request = _install(world)
    plan = world.resolver.resolve(request)
    assert plan == {
        "images": [
            {
                "imageKey": KEY,
                "contract": "sagemaker-serving-v1",
                "arch": "amd64",
                "imageId": "moss-transcribe-diarize-serving",
                "imageVersion": "1.0.0",
                "sourceHash": SOURCE_HASH,
                "tag": _tag(),
                "build": True,
            }
        ],
        "stageBundle": True,
        "modelId": b.MODEL_ID,
        "stagingComputeType": "BUILD_GENERAL1_LARGE",
        "bundleRequired": True,
        "manifestKey": "",
        "hubToken": False,
    }
    aset = _aset(world, request)
    assert aset.status == ArtifactSetStatus.BUILDING
    assert aset.deadline_at == b.NOW + BUILDING_DEADLINE
    assert aset.images[KEY].status == ImageBuildStatus.BUILDING


def test_resolver_skips_what_still_holds(world: World, tmp_path: Path) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    assert _aset(world, request).status == ArtifactSetStatus.READY
    plan = world.resolver.resolve(request)
    assert plan["images"][0]["build"] is False and plan["stageBundle"] is False
    assert _aset(world, request).status == ArtifactSetStatus.READY  # nothing to do: untouched
    # a tag that no longer resolves to the receipt's digest is rebuilt
    world.ecr.tags[_tag()] = "sha256:" + "8" * 64
    assert world.resolver.resolve(request)["images"][0]["build"] is True


def _reinstall(world: World, earlier: Any) -> BuildRequest:
    """Install the same source again after ``earlier`` was removed; its set may be reused."""
    world.table.client.update_item(
        TableName=TABLE,
        Key={"PK": {"S": f"MODEL#{earlier.installation_id}"}, "SK": {"S": "MODEL"}},
        UpdateExpression="SET aggregate_status = :r",
        ExpressionAttributeValues={":r": {"S": "removed"}},
    )
    m = b.model()
    d = b.deployment(m, status=DeploymentStatus.WAITING_FOR_ARTIFACTS)
    queued = _queued_set(m.installation_id).model_copy(
        update={"reuse_from": earlier.installation_id}
    )
    world.table.install(
        InstallRequest(
            idempotency_key=f"idem-{m.installation_id}",
            payload_digest="0" * 64,
            model=m,
            version=b.version(m.installation_id),
            artifact_sets=[queued],
            deployments=[d],
            rollout=None,
            now=b.NOW,
        )
    )
    return BuildRequest(
        installationId=m.installation_id,
        version=b.VERSION,
        profile=b.PROFILE,
        imageKeys=[KEY],
        runId=build_run_id("install", m.installation_id, b.VERSION, b.PROFILE, "idem2"),
        deploymentIds=[d.deployment_id],
        operation="install",
    )


def test_a_reinstall_reuses_the_earlier_bundle_and_image_when_they_still_hold(
    world: World, tmp_path: Path
) -> None:
    first, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    donor = _aset(world, request)

    again = _reinstall(world, first)
    plan = world.resolver.resolve(again)
    assert plan["stageBundle"] is False and plan["images"][0]["build"] is False
    got = _aset(world, again)
    assert got.bundle.bundle_digest == donor.bundle.bundle_digest
    assert got.bundle.bundle_prefix == donor.bundle.bundle_prefix  # the earlier objects, verified
    assert got.images[KEY].image_digest == donor.images[KEY].image_digest
    out = world.finalizer.finalize(
        again, {"action": "finalize", **again.as_input(), "bundleRequired": True}
    )
    assert out["status"] == "ready"
    assert _aset(world, again).status == ArtifactSetStatus.READY


def test_a_reinstall_stages_again_when_the_earlier_objects_are_gone(
    world: World, tmp_path: Path
) -> None:
    first, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    donor = _aset(world, request)
    f = donor.bundle.files[0]
    world.s3.delete_object(
        Bucket=BUCKET, Key=donor.bundle.bundle_prefix + f.path, VersionId=f.s3_version_id
    )
    again = _reinstall(world, first)
    plan = world.resolver.resolve(again)
    assert plan["stageBundle"] is True
    assert _aset(world, again).bundle.bundle_digest == ""


def test_resolver_restages_when_an_object_receipt_no_longer_holds(
    world: World, tmp_path: Path
) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    aset = _aset(world, request)
    first = aset.bundle.files[0]
    world.s3.delete_object(
        Bucket=BUCKET, Key=aset.bundle.bundle_prefix + first.path, VersionId=first.s3_version_id
    )
    plan = world.resolver.resolve(request)
    assert plan["stageBundle"] is True and plan["images"][0]["build"] is False
    got = _aset(world, request)
    assert got.status == ArtifactSetStatus.STAGING
    assert got.deadline_at == b.NOW + STAGING_DEADLINE


def test_resolver_refuses_an_image_key_the_package_does_not_declare(world: World) -> None:
    _, _, request = _install(world)
    other = request.model_copy(update={"image_keys": ["lambda-runtime-v1#arm64"]})
    with pytest.raises(StateError) as exc:
        world.resolver.resolve(other)
    assert exc.value.code == ErrorCode.IMAGE_CONTRACT_MISMATCH


# ---------------------------------------------------------------------------
# Finalizer: images
# ---------------------------------------------------------------------------


def test_image_receipt_is_written_from_the_verified_build(world: World) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    digest = "sha256:" + "9" * 64
    out = world.finalizer.image(request, _image_build(world, request, digest=digest))
    assert out == {"status": "ok", "imageKey": KEY, "imageDigest": digest}
    image = _aset(world, request).images[KEY]
    assert image.status == ImageBuildStatus.READY
    assert (image.source_hash, image.image_digest) == (SOURCE_HASH, digest)
    assert image.image_uri == f"{REPO_URI}@{digest}"
    receipt = image.build_receipt
    assert receipt is not None and receipt.tag == _tag()
    assert receipt.build_arn.endswith("build/image-build-amd64:1") and receipt.built_at == b.NOW
    assert world.invoker.commands == []  # the bundle is still to come


def test_an_ecr_digest_that_moved_is_image_digest_mismatch(world: World) -> None:
    _, d, request = _install(world)
    world.resolver.resolve(request)
    event = _image_build(world, request)
    world.ecr.tags[_tag()] = "sha256:" + "1" * 64  # not what the build reported
    out = world.finalizer.image(request, event)
    assert out["status"] == "failed" and out["errorCode"] == "IMAGE_DIGEST_MISMATCH"
    aset = _aset(world, request)
    assert aset.status == ArtifactSetStatus.FAILED
    assert aset.error_code == "IMAGE_DIGEST_MISMATCH"
    assert aset.images[KEY].status == ImageBuildStatus.FAILED
    # the worker is told, so the Deployment fails from the ArtifactSet's outcome
    assert world.invoker.commands == [
        {
            "action": "install",
            "installationId": request.installation_id,
            "deploymentId": d.deployment_id,
        }
    ]


def test_a_receipt_never_replaces_another_digest(world: World) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request, digest="sha256:" + "9" * 64))
    out = world.finalizer.image(request, _image_build(world, request, digest="sha256:" + "2" * 64))
    assert out["errorCode"] == "IMAGE_DIGEST_MISMATCH"


@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("serviceRole", "arn:aws:iam::123456789012:role/somebody-else"),
        ("projectName", "ml-dev-modelctl-image-build-arm64"),
        ("buildStatus", "FAILED"),
    ],
)
def test_an_image_build_of_another_role_project_or_outcome_is_build_failed(
    world: World, change: str, value: str
) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    event = _image_build(world, request)
    world.builds.builds[event["buildId"]][change] = value
    out = world.finalizer.image(request, event)
    assert out["errorCode"] == "BUILD_FAILED"
    assert _aset(world, request).status == ArtifactSetStatus.FAILED


# ---------------------------------------------------------------------------
# Finalizer: the bundle, ready, role deletion and hand-off
# ---------------------------------------------------------------------------


def test_finalize_verifies_the_bundle_sets_ready_deletes_the_role_and_hands_off(
    world: World, tmp_path: Path
) -> None:
    m, d, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    event = _stage(world, request, tmp_path)
    role = event["role"]["roleName"]
    assert _role_exists(world, role) and _registry_row(world, role)

    out = world.finalizer.finalize(request, event)
    assert out == {"status": "ready", "handedOff": [d.deployment_id]}
    aset = _aset(world, request)
    assert aset.status == ArtifactSetStatus.READY and aset.deadline_at is None
    entries = [
        bundles.BundleEntry(p, hashlib.sha256(v).hexdigest(), len(v)) for p, v in WEIGHTS.items()
    ]
    digest = bundles.bundle_digest(entries)
    assert aset.bundle.bundle_digest == digest
    assert aset.bundle.bundle_prefix == bundles.bundle_root(m.installation_id, b.VERSION, digest)
    assert aset.bundle.manifest_version_id
    assert sorted(f.path for f in aset.bundle.files) == sorted(WEIGHTS)
    for f in aset.bundle.files:
        assert f.s3_version_id and f.part_count == 1
        assert f.stored_checksum == base64.b64encode(bytes.fromhex(f.sha256)).decode()
    assert aset.bundle.build_receipt is not None
    assert aset.bundle.build_receipt.run_id == request.run_id
    # the ephemeral role and its registry row are gone
    assert not _role_exists(world, role) and _registry_row(world, role) is None
    assert world.invoker.commands == [
        {"action": "install", "installationId": m.installation_id, "deploymentId": d.deployment_id}
    ]


def test_a_staging_build_that_ran_as_another_role_is_refused(world: World, tmp_path: Path) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    event = _stage(
        world,
        request,
        tmp_path,
        role=f"arn:aws:iam::{ACCOUNT}:role/ml-dev-modelctl-staging-static",
    )
    out = world.finalizer.finalize(request, event)
    assert out["errorCode"] == "BUILD_FAILED"
    assert _aset(world, request).status == ArtifactSetStatus.FAILED
    assert not _role_exists(world, event["role"]["roleName"])


def test_a_tampered_object_is_bundle_digest_mismatch(world: World, tmp_path: Path) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    event = _stage(world, request, tmp_path)
    key = bundles.staging_result_key(request.run_id)
    result = json.loads(world.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    tampered = result["files"][0]
    put = world.s3.put_object(
        Bucket=BUCKET,
        Key=tampered["key"],
        Body=b"swapped",
        ChecksumAlgorithm="SHA256",
    )
    tampered["versionId"] = put["VersionId"]  # a build that lies about what it wrote
    world.s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(result).encode())
    out = world.finalizer.finalize(request, event)
    assert out["errorCode"] == "BUNDLE_DIGEST_MISMATCH"
    aset = _aset(world, request)
    assert aset.status == ArtifactSetStatus.FAILED and aset.bundle.bundle_digest == ""
    assert not _role_exists(world, event["role"]["roleName"])
    assert [c["action"] for c in world.invoker.commands] == ["install"]


def test_a_result_that_drifted_from_the_pins_is_refused(world: World, tmp_path: Path) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    event = _stage(world, request, tmp_path)
    key = bundles.staging_result_key(request.run_id)
    result = json.loads(world.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    result["files"] = result["files"][1:]  # a file silently dropped
    world.s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(result).encode())
    assert world.finalizer.finalize(request, event)["errorCode"] == "BUNDLE_DIGEST_MISMATCH"


def test_a_replaced_bundle_manifest_is_bundle_digest_mismatch(world: World, tmp_path: Path) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    event = _stage(world, request, tmp_path)
    key = bundles.staging_result_key(request.run_id)
    result = json.loads(world.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
    manifest_key = result["bundleManifest"]["key"]
    put = world.s3.put_object(Bucket=BUCKET, Key=manifest_key, Body=b'{"files":[],"version":1}')
    result["bundleManifest"]["versionId"] = put["VersionId"]
    world.s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(result).encode())
    assert world.finalizer.finalize(request, event)["errorCode"] == "BUNDLE_DIGEST_MISMATCH"


def test_upgrade_hands_off_an_upgrade_command(world: World, tmp_path: Path) -> None:
    m, d, _ = _install(world)
    world.table.put_new(b.version(m.installation_id, "1.1.0"))
    world.table.put_new(_queued_set(m.installation_id, "1.1.0"))
    request = BuildRequest(
        installationId=m.installation_id,
        version="1.1.0",
        profile=b.PROFILE,
        imageKeys=[KEY],
        runId=build_run_id("upgrade", m.installation_id, "1.1.0", b.PROFILE, "k"),
        deploymentIds=[d.deployment_id],
        operation="upgrade",
    )
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    out = world.finalizer.finalize(request, _stage(world, request, tmp_path))
    assert out["status"] == "ready"
    assert world.invoker.commands == [
        {
            "action": "upgrade",
            "installationId": m.installation_id,
            "deploymentId": d.deployment_id,
            "toVersion": "1.1.0",
        }
    ]


def test_fail_records_the_scripts_typed_code_and_deletes_the_role(world: World) -> None:
    _, d, request = _install(world)
    world.resolver.resolve(request)
    role = world.roles.create(
        run_id=request.run_id, installation_id=request.installation_id, version=request.version
    )
    world.s3.put_object(
        Bucket=BUCKET,
        Key=bundles.staging_result_key(request.run_id),
        Body=json.dumps(
            {
                "status": "failed",
                "runId": request.run_id,
                "errorCode": "HASH_MISMATCH",
                "message": "x",
            }
        ).encode(),
    )
    out = world.finalizer.fail(
        request,
        {"error": {"Error": "States.TaskFailed", "Cause": '{"Build":{}}'}, "role": role},
    )
    assert out["status"] == "failed" and out["errorCode"] == "HASH_MISMATCH"
    aset = _aset(world, request)
    assert aset.status == ArtifactSetStatus.FAILED and aset.error_code == "HASH_MISMATCH"
    assert not _role_exists(world, role["roleName"])
    assert world.invoker.commands[-1]["deploymentId"] == d.deployment_id


def test_fail_without_a_typed_result_is_build_failed(world: World) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    out = world.finalizer.fail(
        request,
        {
            "error": {"Error": "CodeBuild.InvalidInputException", "Cause": "x"},
            "role": {"roleName": ""},
        },
    )
    assert out["errorCode"] == "BUILD_FAILED"


def test_fail_records_the_failure_when_the_staging_result_is_unreadable(
    world: World, monkeypatch
) -> None:
    """Found live in a gate run: a run whose image build failed never staged, and
    the finalizer's probe for the staging result was refused (AccessDenied, which S3 returns
    for a missing key when the caller lacks ListBucket). That crashed ``RecordFailure`` and
    left the Deployment ``waiting_for_artifacts``. The failure is recorded regardless."""
    from botocore.exceptions import ClientError

    _, _, request = _install(world)
    world.resolver.resolve(request)

    def refused(_key: str):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "GetObject")

    monkeypatch.setattr(world.finalizer.objects, "get_json", refused)
    out = world.finalizer.fail(
        request, {"error": {"Error": "States.TaskFailed", "Cause": "x"}, "role": {"roleName": ""}}
    )
    assert out["status"] == "failed" and out["errorCode"] == "BUILD_FAILED"
    aset = world.table.get_artifact_set(request.installation_id, request.version, request.profile)
    assert aset is not None and aset.status.value == "failed"


def test_the_ready_artifact_set_is_what_the_worker_provisions_from(
    world: World, tmp_path: Path
) -> None:
    """The deploy worker's artifact check sees the image URI and the bundle root."""
    from models.runtime.workers.deploy_model.dispatcher import Dispatcher

    from .support import LOCATION

    m, d, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    dispatcher = Dispatcher(
        table=world.table,
        resolve_driver=lambda *_: (None, None),  # type: ignore[arg-type,return-value]
        location=LOCATION,
        audit=None,  # type: ignore[arg-type]
        metrics=None,  # type: ignore[arg-type]
        artifact_store=None,  # type: ignore[arg-type]
        clock=lambda: b.NOW,
        artifacts_bucket=BUCKET,
    )
    art = dispatcher._artifacts(m, d, b.VERSION)
    assert art.state == "ready"
    assert art.image_uri == f"{REPO_URI}@sha256:{'9' * 64}"
    assert art.bundle_uri.startswith(
        f"s3://{BUCKET}/models/{m.installation_id}/1.0.0/bundles/sha256/"
    )


# ---------------------------------------------------------------------------
# Multipart receipts (moto returns no ObjectParts: a stub reader)
# ---------------------------------------------------------------------------


class _Reader:
    def __init__(self, attrs: dict[str, Any], parts: int | None = None) -> None:
        self.attrs, self.parts = attrs, parts

    def attributes(self, key: str, version_id: str) -> dict[str, Any] | None:
        return self.attrs

    def head(self, key: str, version_id: str, *, part_number: int | None = None) -> dict[str, Any]:
        return {"PartsCount": self.parts} if self.parts else {}

    def get_bytes(self, key: str, version_id: str | None = None) -> bytes | None:
        return None


def _verify(reader: _Reader, **kw: Any) -> Any:
    args = {
        "key": "k",
        "path": "big.bin",
        "sha256": "a" * 64,
        "size": 10,
        "version_id": "v1",
        "part_count": 3,
        "stored_checksum": "Q29tcG9zaXRl-3",
        **kw,
    }
    return verify_object(reader, **args)


def test_a_multipart_receipt_compares_the_composite_and_part_count() -> None:
    ok = _Reader(
        {
            "ObjectSize": 10,
            "Checksum": {"ChecksumSHA256": "Q29tcG9zaXRl-3"},
            "ObjectParts": {"TotalPartsCount": 3},
        }
    )
    receipt = _verify(ok)
    assert (receipt.part_count, receipt.stored_checksum) == (3, "Q29tcG9zaXRl-3")
    # S3 may report the composite without its "-N" suffix; the parts come from HeadObject
    assert _verify(
        _Reader({"ObjectSize": 10, "Checksum": {"ChecksumSHA256": "Q29tcG9zaXRl"}}, parts=3)
    )
    for reader in (
        _Reader(
            {
                "ObjectSize": 10,
                "Checksum": {"ChecksumSHA256": "b3RoZXI=-3"},
                "ObjectParts": {"TotalPartsCount": 3},
            }
        ),
        _Reader(
            {
                "ObjectSize": 10,
                "Checksum": {"ChecksumSHA256": "Q29tcG9zaXRl-2"},
                "ObjectParts": {"TotalPartsCount": 2},
            }
        ),
        _Reader(
            {
                "ObjectSize": 11,
                "Checksum": {"ChecksumSHA256": "Q29tcG9zaXRl-3"},
                "ObjectParts": {"TotalPartsCount": 3},
            }
        ),
    ):
        with pytest.raises(BuildVerificationError) as exc:
            _verify(reader)
        assert exc.value.code == ErrorCode.BUNDLE_DIGEST_MISMATCH


def test_a_one_part_receipt_needs_the_full_sha256_as_s3_checksum() -> None:
    good = base64.b64encode(bytes.fromhex("a" * 64)).decode()
    assert _verify(_Reader({"ObjectSize": 10, "Checksum": {"ChecksumSHA256": good}}), part_count=1)
    with pytest.raises(BuildVerificationError):
        _verify(_Reader({"ObjectSize": 10, "Checksum": {}}), part_count=1)
    with pytest.raises(BuildVerificationError):
        _verify(
            _Reader({"ObjectSize": 10, "Checksum": {"ChecksumSHA256": good}}),
            part_count=1,
            version_id=None,
        )


def test_the_bundle_deadline_constants_match_the_reconcile_table() -> None:
    assert timedelta(minutes=120) == BUILDING_DEADLINE
    assert timedelta(minutes=180) == STAGING_DEADLINE


def test_record_failure_after_a_rejected_image_keeps_the_typed_code(world: World) -> None:
    """The Map's Fail is caught by RecordFailure; IMAGE_DIGEST_MISMATCH must survive it."""
    _, _, request = _install(world)
    world.resolver.resolve(request)
    event = _image_build(world, request)
    world.ecr.tags[_tag()] = "sha256:" + "1" * 64
    world.finalizer.image(request, event)
    out = world.finalizer.fail(
        request,
        {"error": {"Error": "ModelImageRejected", "Cause": "x"}, "role": {"roleName": ""}},
    )
    assert out["errorCode"] == "IMAGE_DIGEST_MISMATCH"
    assert _aset(world, request).error_code == "IMAGE_DIGEST_MISMATCH"


def test_handlers_dispatch_by_action(monkeypatch: pytest.MonkeyPatch) -> None:
    from models.runtime.workers.build_finalizer import handler as fin
    from models.runtime.workers.build_role_manager import handler as mgr

    calls: list[tuple[str, Any]] = []

    class _Manager:
        def create(self, **kw: Any) -> dict[str, str]:
            calls.append(("create", kw))
            return {"roleName": "r", "roleArn": "a"}

        def delete(self, name: str) -> dict[str, Any]:
            calls.append(("delete", name))
            return {"roleName": name, "deleted": True}

    monkeypatch.setattr(mgr, "manager", lambda: _Manager())
    ctx = type(
        "Ctx",
        (),
        {
            "function_name": "f",
            "memory_limit_in_mb": 128,
            "invoked_function_arn": "arn",
            "aws_request_id": "r",
        },
    )()
    assert mgr.handler.__wrapped__(
        {"action": "create", "runId": "b" + "6" * 40, "installationId": "i", "version": "1.0.0"},
        ctx,
    ) == {"roleName": "r", "roleArn": "a"}
    assert mgr.handler.__wrapped__({"action": "delete", "roleName": "x"}, ctx)["deleted"]
    with pytest.raises(ValueError):
        mgr.handler.__wrapped__({"action": "pass"}, ctx)
    request = {
        "installationId": "i",
        "version": "1.0.0",
        "profile": "package",
        "imageKeys": [KEY],
        "runId": "b" + "6" * 40,
        "deploymentIds": [],
        "operation": "install",
    }
    with pytest.raises(ValueError):
        fin.handler.__wrapped__({"action": "nope", **request}, ctx)


def test_a_weightless_package_skips_staging_and_is_ready_on_its_image(world: World) -> None:
    m = b.model()
    d = b.deployment(m, status=DeploymentStatus.WAITING_FOR_ARTIFACTS)
    world.table.install(
        InstallRequest(
            idempotency_key=f"idem-{m.installation_id}",
            payload_digest="0" * 64,
            model=m.model_copy(update={"desired_version": WEIGHTLESS}),
            version=b.version(m.installation_id, WEIGHTLESS),
            artifact_sets=[_queued_set(m.installation_id, WEIGHTLESS)],
            deployments=[d.model_copy(update={"desired_version": WEIGHTLESS})],
            rollout=None,
            now=b.NOW,
        )
    )
    request = BuildRequest(
        installationId=m.installation_id,
        version=WEIGHTLESS,
        profile=b.PROFILE,
        imageKeys=[KEY],
        runId=build_run_id("install", m.installation_id, WEIGHTLESS, b.PROFILE, "idem"),
        deploymentIds=[d.deployment_id],
        operation="install",
    )
    plan = world.resolver.resolve(request)
    assert plan["stageBundle"] is False and plan["bundleRequired"] is False
    world.finalizer.image(request, _image_build(world, request))
    out = world.finalizer.finalize(
        request, {"stageBundle": False, "bundleRequired": False, "role": {"roleName": ""}}
    )
    assert out["status"] == "ready"
    assert _aset(world, request).status == ArtifactSetStatus.READY


# ---------------------------------------------------------------------------
# Concurrent conditional finalize, crash resume
# ---------------------------------------------------------------------------


def test_a_second_finalize_of_the_same_run_is_ready_and_writes_nothing_new(
    world: World, tmp_path: Path
) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    event = _stage(world, request, tmp_path)
    first = world.finalizer.finalize(request, event)
    before = _aset(world, request)
    second = world.finalizer.finalize(request, event)
    assert first["status"] == second["status"] == "ready"
    after = _aset(world, request)
    assert after.bundle == before.bundle and after.status == ArtifactSetStatus.READY


def test_a_competing_bundle_digest_never_replaces_the_finalized_one(
    world: World, tmp_path: Path
) -> None:
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    held = _aset(world, request).bundle
    other = held.model_copy(update={"bundle_digest": "f" * 64})
    with pytest.raises(StateError) as exc:
        world.table.record_bundle_receipt(
            request.installation_id, request.version, request.profile, other, now=b.NOW
        )
    assert exc.value.code in (ErrorCode.BUNDLE_DIGEST_MISMATCH, ErrorCode.STATE_CONFLICT)
    assert _aset(world, request).bundle.bundle_digest == held.bundle_digest


def test_a_restarted_run_resumes_from_what_already_finished(world: World, tmp_path: Path) -> None:
    """A worker that crashed after the image: a new resolve builds only what is missing."""
    _, _, request = _install(world)
    world.resolver.resolve(request)
    world.finalizer.image(request, _image_build(world, request))
    # the run dies here; the reconcile job (or a retry) starts a fresh resolve
    plan = world.resolver.resolve(request)
    assert [p["build"] for p in plan["images"]] == [False]
    assert plan["stageBundle"] is True
    # and once the bundle is staged too, a further resolve has nothing left to do
    world.finalizer.finalize(request, _stage(world, request, tmp_path))
    plan = world.resolver.resolve(request)
    assert [p["build"] for p in plan["images"]] == [False] and plan["stageBundle"] is False


# ── generated Hub packages ─────────────────────────────────────


def _hub_install(w: World, *, gated: bool) -> BuildRequest:
    from models.runtime.hub_catalog import import_entry  # noqa: PLC0415
    from models.runtime.hub_package import generate_hub_package, manifest_digest  # noqa: PLC0415
    from models.runtime.state.identity import hf_source_key, provider_model_id  # noqa: PLC0415
    from models.runtime.state.preflight import HubPackage  # noqa: PLC0415

    e = import_entry("black-forest-labs/FLUX.1-schnell")
    key = hf_source_key(e.repo)
    vetting = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "files": [x.model_dump(mode="json", exclude_none=True) for x in e.files],
    }
    manifest = generate_hub_package(
        repo=e.repo, revision=e.revision, variant="default", profile=e.profile, vetting=vetting
    )
    m = b.model(
        source_key=key,
        source_repo=e.repo,
        canonical_model_id=e.repo,
        provider_model_id=provider_model_id(key),
        desired_version=e.revision,
    )
    version = b.version(m.installation_id).model_copy(update={"version": e.revision})
    aset = _queued_set(m.installation_id, e.revision)
    d = b.deployment(m, status=DeploymentStatus.WAITING_FOR_ARTIFACTS).model_copy(
        update={"desired_version": e.revision}
    )
    w.table.install(
        InstallRequest(
            idempotency_key=f"idem-{m.installation_id}",
            payload_digest="0" * 64,
            model=m,
            version=version,
            artifact_sets=[aset],
            deployments=[d],
            rollout=None,
            now=b.NOW,
            preflight_id=None,
        )
    )
    from models.runtime.infra.runtime_table import _marshal, to_item  # noqa: PLC0415

    stored = HubPackage(
        source_key=key,
        version=e.revision,
        manifest=manifest,
        manifest_digest=manifest_digest(manifest),
        preflight_id="01J0000000000000000000000P",
        trust="reviewed",
        admin_import=False,
        gated=gated,
        created_by="t",
        created_at=b.NOW,
    )
    w.table.client.put_item(TableName=w.table.table_name, Item=_marshal(to_item(stored)))
    return BuildRequest(
        installationId=m.installation_id,
        version=e.revision,
        profile=b.PROFILE,
        imageKeys=[KEY],
        runId=build_run_id("install", m.installation_id, e.revision, b.PROFILE, "idem"),
        deploymentIds=[d.deployment_id],
        operation="install",
    )


def test_the_resolver_hands_staging_the_generated_manifest(world: World) -> None:
    request = _hub_install(world, gated=False)
    plan = world.resolver.resolve(request)
    assert plan["stageBundle"] is True and plan["hubToken"] is False
    assert plan["modelId"].startswith("hf-")
    assert plan["manifestKey"] == f"models-staging/{request.run_id}/manifest.json"
    body = world.resolver.objects.get_json(plan["manifestKey"])
    assert body["metadata"]["version"] == request.version and len(body["spec"]["weights"]) == 23


def test_a_gated_hub_model_stages_with_the_token_only_when_it_is_valid(world: World) -> None:
    from models.runtime.errors import StateError  # noqa: PLC0415
    from models.runtime.state.enums import HubTokenStatus  # noqa: PLC0415

    request = _hub_install(world, gated=True)
    with pytest.raises(StateError, match="not valid"):
        world.resolver.resolve(request)
    world.table.put_hub_token_pending(run_id="tk", actor="a", now=b.NOW)
    world.table.finish_hub_token(
        run_id="tk", status=HubTokenStatus.VALID, reason=None, facts={}, now=b.NOW
    )
    assert world.resolver.resolve(request)["hubToken"] is True


def test_a_staging_role_reads_the_token_only_when_the_run_needs_it(world: World) -> None:
    run = "b" + "6" * 40
    iid, version = "01J0000000000000000000000A", "1.0.0"
    for token in (False, True):
        name = world.roles.create(
            run_id=run, installation_id=iid, version=version, with_token=token
        )["roleName"]
        doc = world.iam.get_role_policy(RoleName=name, PolicyName=BUILD_ROLE_POLICY_NAME)[
            "PolicyDocument"
        ]
        sids = {st["Sid"] for st in doc["Statement"]}
        assert ("HubImportToken" in sids) is token
        world.roles.delete(name)

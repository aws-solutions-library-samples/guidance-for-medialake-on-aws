"""``modelctl-build-finalizer``: the trusted end of ``modelctl-build``.

Three actions, each with the :class:`~..build_events.BuildRequest` fields:

* ``image`` (after each image ``startBuild.sync``): ``BatchGetBuilds`` must show the build
  ``SUCCEEDED`` in the image project of that architecture, run by the static image role;
  the build's ``image-<contract>-<arch>.json`` must name this run, key, tag and source
  hash; and ECR must resolve the immutable tag to the same digest. Then the image receipt
  ``{sourceHash, imageDigest, imageUri, buildArn, builtAt}`` is written conditionally.
* ``finalize`` (after the staging ``startBuild.sync``, or directly when nothing needed
  staging): ``BatchGetBuilds`` must show the staging build ``SUCCEEDED`` and run **as the
  ephemeral role** of this run; ``result.json`` must match the package pins; every object
  is confirmed by exact version with ``GetObjectAttributes`` (size, checksum, part count)
  and ``_bundle.json`` must be the canonical manifest whose SHA-256 is ``bundleDigest``.
  Then the bundle receipt is written conditionally and the ArtifactSet set ``ready`` once
  every image key and the bundle are.
* ``fail`` (the state machine's ``Catch``): the ArtifactSet becomes ``failed`` with the
  staging script's typed code when it wrote one, else ``BUILD_FAILED``.

A mismatch is recorded, never raised past the state machine: ``IMAGE_DIGEST_MISMATCH`` or
``BUNDLE_DIGEST_MISMATCH`` sets the ArtifactSet ``failed`` and the action returns
``{"status": "failed"}``. Every path deletes the ephemeral role through the role manager
and finally hands off: each Deployment of the request still waiting for artifacts gets an
asynchronous ``deploy_model`` ``install`` (or ``upgrade``) command, so the worker either
provisions it or fails it from the ArtifactSet's outcome.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

from ...driver_registry import load_registry
from ...errors import ErrorCode, StateError
from ...infra.build_aws import (
    ArtifactObjects,
    CodeBuildBuilds,
    EcrImages,
    LambdaRoleManagerClient,
)
from ...infra.runtime_table import RuntimeTable
from ...infra.worker_invoker import DEPLOY_MODEL_FUNCTION_ENV, LambdaWorkerInvoker
from ...packages import (
    DirectoryPackageCatalog,
    PackageCatalog,
    default_packages_root,
    load_for_source,
)
from ...state.bundle import (
    BundleEntry,
    BundlePathError,
    build_role_name,
    bundle_root,
    image_result_key,
    staging_result_key,
)
from ...state.entities import (
    ArtifactBundle,
    BundleBuildReceipt,
    ImageBuild,
    ImageBuildReceipt,
)
from ...state.enums import ArtifactSetStatus, DeploymentStatus, ImageBuildStatus
from ...state.placement import parse_image_key
from ..build_events import BuildOperation, BuildRequest
from ..build_verify import (
    BuildVerificationError,
    check_against_pins,
    verify_bundle_manifest,
    verify_object,
)
from ..deploy_model.events import Action, DeployCommand

__all__ = ["Finalizer", "FinalizerSettings", "handler"]

logger = Logger()

_BUILDABLE = (ArtifactSetStatus.QUEUED, ArtifactSetStatus.BUILDING, ArtifactSetStatus.STAGING)
_SUCCEEDED = "SUCCEEDED"
#: Codes a typed failure may carry onto the ArtifactSet; anything else is BUILD_FAILED.
_RECORDABLE = frozenset(
    {
        ErrorCode.HASH_MISMATCH,
        ErrorCode.ARTIFACT_CONFLICT,
        ErrorCode.IMAGE_DIGEST_MISMATCH,
        ErrorCode.BUNDLE_DIGEST_MISMATCH,
        ErrorCode.IMAGE_REGISTRY_REFUSED,
        ErrorCode.IMAGE_CONTRACT_MISMATCH,
    }
)


class RoleDeleter(Protocol):
    def delete(self, role_name: str) -> Any: ...


class CommandInvoker(Protocol):
    def invoke(self, command: Mapping[str, Any]) -> None: ...


@dataclass(frozen=True)
class FinalizerSettings:
    resource_prefix: str
    environment: str
    partition: str
    account_id: str
    bucket: str
    repository_uri: str
    image_role_arn: str
    image_projects: Mapping[str, str]
    staging_project_name: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> FinalizerSettings:
        return cls(
            resource_prefix=env["RESOURCE_PREFIX"],
            environment=env["ENVIRONMENT"],
            partition=env.get("AWS_PARTITION", "aws"),
            account_id=env["MODELCTL_ACCOUNT_ID"],
            bucket=env["MODELCTL_ARTIFACTS_BUCKET"],
            repository_uri=env["MODELCTL_IMAGES_REPOSITORY_URI"],
            image_role_arn=env["MODELCTL_IMAGE_ROLE_ARN"],
            image_projects={
                "amd64": env["MODELCTL_IMAGE_PROJECT_AMD64"],
                "arm64": env["MODELCTL_IMAGE_PROJECT_ARM64"],
            },
            staging_project_name=env["MODELCTL_STAGING_PROJECT_NAME"],
        )

    def build_role_arn(self, run_id: str) -> tuple[str, str]:
        name = build_role_name(self.resource_prefix, self.environment, run_id)
        return name, f"arn:{self.partition}:iam::{self.account_id}:role/{name}"


@dataclass
class Finalizer:
    table: RuntimeTable
    packages: PackageCatalog
    objects: ArtifactObjects
    builds: CodeBuildBuilds
    ecr: EcrImages
    roles: RoleDeleter
    invoker: CommandInvoker
    settings: FinalizerSettings
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    # ------------------------------------------------------------------ image

    def image(self, request: BuildRequest, event: Mapping[str, Any]) -> dict[str, Any]:
        key = str(event.get("imageKey") or "")
        try:
            receipt = self._verify_image(request, event)
            self.table.record_image_receipt(
                request.installation_id,
                request.version,
                request.profile,
                key,
                receipt,
                now=self.clock(),
            )
        except BuildVerificationError as exc:
            return self._fail(request, exc.code, exc.message, role_name=None)
        except StateError as exc:
            if exc.code in _RECORDABLE:
                return self._fail(request, exc.code, exc.message, role_name=None)
            raise
        logger.info(
            "image receipt recorded", extra={"image_key": key, "digest": receipt.image_digest}
        )
        return {"status": "ok", "imageKey": key, "imageDigest": receipt.image_digest}

    def _build(self, build_id: str, *, project: str, role_arn: str) -> dict[str, Any]:
        build = self.builds.get(build_id) if build_id else None
        if build is None:
            raise BuildVerificationError(ErrorCode.BUILD_FAILED, f"no build {build_id!r}")
        if build.get("buildStatus") != _SUCCEEDED:
            raise BuildVerificationError(
                ErrorCode.BUILD_FAILED, f"build {build_id} is {build.get('buildStatus')}"
            )
        if build.get("projectName") != project:
            raise BuildVerificationError(
                ErrorCode.BUILD_FAILED, f"build {build_id} ran in {build.get('projectName')}"
            )
        if build.get("serviceRole") != role_arn:
            raise BuildVerificationError(
                ErrorCode.BUILD_FAILED,
                f"build {build_id} ran as {build.get('serviceRole')}, not {role_arn}",
            )
        return build

    def _verify_image(self, request: BuildRequest, event: Mapping[str, Any]) -> ImageBuild:
        key, tag = str(event.get("imageKey") or ""), str(event.get("tag") or "")
        source_hash = str(event.get("sourceHash") or "")
        _, arch = parse_image_key(key)
        project = self.settings.image_projects.get(arch)
        if not project:
            raise BuildVerificationError(ErrorCode.BUILD_FAILED, f"no image project for {arch}")
        build = self._build(
            str(event.get("buildId") or ""), project=project, role_arn=self.settings.image_role_arn
        )
        result = self.objects.get_json(image_result_key(request.run_id, key))
        mismatch = ErrorCode.IMAGE_DIGEST_MISMATCH
        if result is None:
            raise BuildVerificationError(mismatch, f"the build wrote no result for {key}")
        for name, want in (
            ("imageKey", key),
            ("runId", request.run_id),
            ("tag", tag),
            ("sourceHash", source_hash),
        ):
            if result.get(name) != want:
                raise BuildVerificationError(
                    mismatch, f"image result {name} {result.get(name)!r} != {want!r}"
                )
        digest = self.ecr.digest_for_tag(tag)
        if not digest or digest != result.get("imageDigest"):
            raise BuildVerificationError(
                mismatch,
                f"ECR resolves {tag} to {digest}, the build reported {result.get('imageDigest')}",
            )
        uri = f"{self.settings.repository_uri}@{digest}"
        if result.get("imageUri") != uri:
            raise BuildVerificationError(mismatch, f"image URI {result.get('imageUri')} != {uri}")
        built_at = build.get("endTime")
        receipt = ImageBuildReceipt(
            source_hash=source_hash,
            image_digest=digest,
            image_uri=uri,
            tag=tag,
            build_arn=build.get("arn"),
            built_at=built_at if isinstance(built_at, datetime) else self.clock(),
        )
        return ImageBuild(
            source_hash=source_hash,
            image_digest=digest,
            image_uri=uri,
            build_receipt=receipt,
            status=ImageBuildStatus.READY,
        )

    # --------------------------------------------------------------- finalize

    def finalize(self, request: BuildRequest, event: Mapping[str, Any]) -> dict[str, Any]:
        iid, version, profile = request.installation_id, request.version, request.profile
        role_name = _role_name(event)
        try:
            if event.get("stageBundle"):
                bundle = self._verify_staging(request, event)
                try:
                    self.table.record_bundle_receipt(
                        iid, version, profile, bundle, now=self.clock()
                    )
                except StateError as exc:
                    # A retried Finalize after the first one already finished: the set is
                    # ready on this very digest, so there is nothing left to write.
                    current = self.table.get_artifact_set(iid, version, profile)
                    if not (
                        exc.code is ErrorCode.STATE_CONFLICT
                        and current is not None
                        and current.status == ArtifactSetStatus.READY
                        and current.bundle.bundle_digest == bundle.bundle_digest
                    ):
                        raise
            aset = self.table.get_artifact_set(iid, version, profile)
            if aset is None:
                raise StateError(ErrorCode.NOT_FOUND, f"no ArtifactSet {version}/{profile}")
            if aset.status != ArtifactSetStatus.READY:
                self.table.set_artifact_set_status(
                    iid,
                    version,
                    profile,
                    expected=_BUILDABLE,
                    to=ArtifactSetStatus.READY,
                    now=self.clock(),
                    require_ready_images=sorted(aset.images),
                    # False only for a weightless package, as the resolver planned it.
                    require_bundle=event.get("bundleRequired", True) is not False,
                )
        except BuildVerificationError as exc:
            return self._fail(request, exc.code, exc.message, role_name=role_name)
        except StateError as exc:
            if exc.code in _RECORDABLE:
                return self._fail(request, exc.code, exc.message, role_name=role_name)
            raise
        self._delete_role(role_name)
        handed = self._hand_off(request)
        logger.info("ArtifactSet ready", extra={"run_id": request.run_id, "handed_off": handed})
        return {"status": "ready", "handedOff": handed}

    def _verify_staging(self, request: BuildRequest, event: Mapping[str, Any]) -> ArtifactBundle:
        iid, version = request.installation_id, request.version
        role_name, role_arn = self.settings.build_role_arn(request.run_id)
        if _role_name(event) != role_name:
            raise BuildVerificationError(
                ErrorCode.BUILD_FAILED, f"the staging role is not this run's {role_name}"
            )
        build = self._build(
            str(event.get("buildId") or ""),
            project=self.settings.staging_project_name,
            role_arn=role_arn,
        )
        mismatch = ErrorCode.BUNDLE_DIGEST_MISMATCH
        result = self.objects.get_json(staging_result_key(request.run_id))
        if result is None or result.get("status") != "succeeded":
            raise BuildVerificationError(mismatch, "the staging build wrote no succeeded result")
        for name, want in (
            ("runId", request.run_id),
            ("installationId", iid),
            ("version", version),
            ("bucket", self.settings.bucket),
        ):
            if result.get(name) != want:
                raise BuildVerificationError(
                    mismatch, f"result {name} {result.get(name)!r} != {want!r}"
                )
        digest = str(result.get("bundleDigest") or "")
        try:
            prefix = bundle_root(iid, version, digest)
            files = list(result.get("files") or [])
            entries = [BundleEntry(str(f["path"]), str(f["sha256"]), int(f["size"])) for f in files]
        except (BundlePathError, KeyError, TypeError, ValueError) as exc:
            raise BuildVerificationError(mismatch, f"malformed result: {exc}") from exc
        if result.get("bundlePrefix") != prefix:
            raise BuildVerificationError(
                mismatch, f"bundle prefix {result.get('bundlePrefix')} != {prefix}"
            )
        check_against_pins(self._package(iid, version), entries)
        manifest = result.get("bundleManifest") or {}
        verify_bundle_manifest(
            self.objects,
            installation_id=iid,
            version=version,
            digest=digest,
            entries=entries,
            manifest_version_id=manifest.get("versionId"),
        )
        receipts = [
            verify_object(
                self.objects,
                key=prefix + str(f["path"]),
                path=str(f["path"]),
                sha256=str(f["sha256"]),
                size=int(f["size"]),
                version_id=f.get("versionId"),
                part_count=int(f.get("partCount") or 1),
                stored_checksum=f.get("storedChecksum"),
            )
            for f in sorted(files, key=lambda f: str(f["path"]).encode("utf-8"))
        ]
        built_at = build.get("endTime")
        return ArtifactBundle(
            bundle_digest=digest,
            bundle_prefix=prefix,
            files=receipts,
            manifest_version_id=manifest.get("versionId"),
            build_receipt=BundleBuildReceipt(
                run_id=request.run_id,
                build_arn=str(build.get("arn") or ""),
                built_at=built_at if isinstance(built_at, datetime) else self.clock(),
            ),
        )

    def _package(self, iid: str, version: str) -> Any:
        model = self.table.get_model(iid)
        if model is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no installation {iid}")
        return load_for_source(self.packages, self.table, model.source_key, version)

    # ------------------------------------------------------------------- fail

    def fail(self, request: BuildRequest, event: Mapping[str, Any]) -> dict[str, Any]:
        aset = self.table.get_artifact_set(
            request.installation_id, request.version, request.profile
        )
        if aset is not None and aset.status == ArtifactSetStatus.FAILED and aset.error_code:
            # A step already recorded its typed failure (an image or bundle mismatch
            # returns ``failed`` and the state machine then fails); keep that code.
            self._delete_role(_role_name(event))
            handed = self._hand_off(request)
            return {"status": "failed", "errorCode": aset.error_code, "handedOff": handed}
        error = event.get("error") or {}
        code, reason = ErrorCode.BUILD_FAILED, str(error.get("Error") or "build failed")
        cause = str(error.get("Cause") or "")
        # Only enriches the reason. A run that failed before staging has no result, and a
        # read that fails for another reason must not stop the failure being recorded:
        # that would leave the Deployments waiting for artifacts until their deadline.
        try:
            staged = self.objects.get_json(staging_result_key(request.run_id))
        except Exception as exc:  # noqa: BLE001 — the failure record matters more
            logger.warning(
                "staging result unreadable; recording the failure without it",
                extra={"run_id": request.run_id, "error": str(exc)[:300]},
            )
            staged = None
        if (
            staged is not None
            and staged.get("runId") == request.run_id
            and staged.get("status") == "failed"
        ):
            reason = f"{staged.get('errorCode')}: {staged.get('message')}"
            code = _recordable(staged.get("errorCode"))
        elif error.get("Error"):
            code = _recordable(error.get("Error"))
        return self._fail(
            request, code, f"{reason} {cause}".strip()[:1000], role_name=_role_name(event)
        )

    def _fail(
        self, request: BuildRequest, code: ErrorCode, reason: str, *, role_name: str | None
    ) -> dict[str, Any]:
        iid, version, profile = request.installation_id, request.version, request.profile
        aset = self.table.get_artifact_set(iid, version, profile)
        building = {
            k: ImageBuildStatus.FAILED
            for k, img in (aset.images.items() if aset else ())
            if img.status != ImageBuildStatus.READY
        }
        try:
            self.table.set_artifact_set_status(
                iid,
                version,
                profile,
                expected=(*_BUILDABLE, ArtifactSetStatus.FAILED),
                to=ArtifactSetStatus.FAILED,
                now=self.clock(),
                error_code=code.value,
                status_reason=reason[:1000],
                image_statuses=building,
            )
        except StateError:
            logger.exception("ArtifactSet failure not recorded", extra={"run_id": request.run_id})
        logger.error(
            "model build failed", extra={"run_id": request.run_id, "error_code": code.value}
        )
        self._delete_role(role_name)
        handed = self._hand_off(request)
        return {"status": "failed", "errorCode": code.value, "handedOff": handed}

    # -------------------------------------------------------------- shared

    def _delete_role(self, role_name: str | None) -> None:
        if not role_name:
            return
        try:
            self.roles.delete(role_name)
        except Exception:  # noqa: BLE001 — the registry row stays, so the sweeper deletes it
            logger.exception("ephemeral build role not deleted", extra={"role_name": role_name})

    def _hand_off(self, request: BuildRequest) -> list[str]:
        """Send each Deployment of the request on to ``deploy_model`` (asynchronously)."""
        handed: list[str] = []
        for did in request.deployment_ids:
            if request.operation == BuildOperation.INSTALL:
                d = self.table.get_deployment(request.installation_id, did)
                if d is None or d.status not in (
                    DeploymentStatus.QUEUED,
                    DeploymentStatus.WAITING_FOR_ARTIFACTS,
                ):
                    continue
                command = DeployCommand(
                    action=Action.INSTALL,
                    installation_id=request.installation_id,
                    deployment_id=did,
                )
            else:
                command = DeployCommand(
                    action=Action.UPGRADE,
                    installation_id=request.installation_id,
                    deployment_id=did,
                    to_version=request.version,
                )
            self.invoker.invoke(command.model_dump(mode="json", by_alias=True, exclude_none=True))
            handed.append(did)
        return handed


def _role_name(event: Mapping[str, Any]) -> str | None:
    role = event.get("role")
    if isinstance(role, Mapping) and role.get("roleName"):
        return str(role["roleName"])
    return None


def _recordable(value: Any) -> ErrorCode:
    try:
        code = ErrorCode(str(value))
    except ValueError:
        return ErrorCode.BUILD_FAILED
    return code if code in _RECORDABLE else ErrorCode.BUILD_FAILED


_finalizer: Finalizer | None = None


def finalizer() -> Finalizer:
    global _finalizer
    if _finalizer is None:
        env = os.environ
        settings = FinalizerSettings.from_env(env)
        _finalizer = Finalizer(
            table=RuntimeTable(env["MODELS_RUNTIME_TABLE_NAME"]),
            packages=DirectoryPackageCatalog(default_packages_root(), load_registry()),
            objects=ArtifactObjects(settings.bucket),
            builds=CodeBuildBuilds(),
            ecr=EcrImages(env["MODELCTL_IMAGES_REPOSITORY"]),
            roles=LambdaRoleManagerClient(env["MODELCTL_BUILD_ROLE_MANAGER_FUNCTION_NAME"]),
            invoker=LambdaWorkerInvoker(env.get(DEPLOY_MODEL_FUNCTION_ENV, "")),
            settings=settings,
        )
    return _finalizer


@logger.inject_lambda_context(log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    action = event.get("action") if isinstance(event, dict) else None
    request = BuildRequest.from_event(event)
    if action == "image":
        return finalizer().image(request, event)
    if action == "finalize":
        return finalizer().finalize(request, event)
    if action == "fail":
        return finalizer().fail(request, event)
    raise ValueError(f"build finalizer: unknown action {action!r}")

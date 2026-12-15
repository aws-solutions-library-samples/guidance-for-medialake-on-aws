"""``modelctl-build-resolver``: the first step of ``modelctl-build``.

Input: the :class:`~..build_events.BuildRequest`. Output (the state machine's ``$.plan``)::

    {"images": [ImagePlan...], "stageBundle": bool, "modelId": str}

For each image key the ArtifactSet needs:

* a ``ref`` image (``extensions/images/<id>/<version>``) gets its source hash from the
  bundled index and the content-addressed tag ``<id>-<version>-<contract>-<arch>-<sha12>``;
  it is skipped only when the stored receipt's source hash matches and the immutable tag
  still resolves to the receipt's digest;
* a DLC ``uri`` image is never built: it must be digest-pinned in an allowed DLC registry
  (``IMAGE_REGISTRY_REFUSED`` otherwise), and its receipt is recorded here.

The bundle is skipped only when the ArtifactSet's receipt still holds object by object
(:func:`..build_verify.bundle_receipt_holds`). When anything is to be built the
ArtifactSet moves to ``building`` (images) or ``staging`` (bundle only) with its state
deadline, so the reconcile job can find a run that stalls.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

from ...driver_registry import load_registry
from ...errors import ErrorCode, StateError
from ...image_sources import ImageSourceIndex, default_image_sources
from ...infra.build_aws import ArtifactObjects, EcrImages
from ...infra.runtime_table import RuntimeTable
from ...manifest import ValidatedModelPackage
from ...packages import (
    DirectoryPackageCatalog,
    PackageCatalog,
    default_packages_root,
    load_for_source,
)
from ...state.bundle import image_tag, parse_image_ref, staging_prefix
from ...state.entities import ArtifactSet, ImageBuild, ImageBuildReceipt
from ...state.enums import ArtifactSetStatus, HubTokenStatus, ImageBuildStatus, SourceKind
from ...state.identity import parse_source_key
from ...state.placement import parse_image_key
from ..build_events import BuildRequest, ImagePlan
from ..build_verify import bundle_owner, bundle_receipt_holds

__all__ = [
    "ALLOWED_DLC_ACCOUNTS",
    "HEAVY_RECIPES",
    "STAGING_COMPUTE_DEFAULT",
    "STAGING_COMPUTE_HEAVY",
    "staging_compute_type",
    "BUILDING_DEADLINE",
    "STAGING_DEADLINE",
    "Resolver",
    "handler",
]

logger = Logger()

#: Deadlines of the two in-progress ArtifactSet states.
BUILDING_DEADLINE = timedelta(minutes=120)
STAGING_DEADLINE = timedelta(minutes=180)
#: DLC images are pulled by digest from AWS's DLC registries only.
ALLOWED_DLC_ACCOUNTS = frozenset({"763104351884", "683313688378"})
_DLC_URI = re.compile(
    r"^(?P<account>\d{12})\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com(?:\.cn)?/[^@\s]+"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
)


#: Export recipes whose peak memory exceeds the LARGE (16 GB) staging container. The same
#: set as ``scripts/audio_model_exports.py`` ``HEAVY_RECIPES`` (that module cannot be
#: imported here: it lives with the build tools); a test keeps the two equal.
HEAVY_RECIPES: frozenset[str] = frozenset({"decider-onnx-q8"})
STAGING_COMPUTE_DEFAULT = "BUILD_GENERAL1_LARGE"
STAGING_COMPUTE_HEAVY = "BUILD_GENERAL1_2XLARGE"


def staging_compute_type(package: ValidatedModelPackage) -> str:
    """2XLARGE when any export pin names a heavy recipe, else the project's LARGE."""
    for pin in package.package.spec.weights:
        recipe = getattr(pin.upstream, "recipe", None)
        if recipe and recipe.partition("@")[0] in HEAVY_RECIPES:
            return STAGING_COMPUTE_HEAVY
    return STAGING_COMPUTE_DEFAULT


@dataclass
class Resolver:
    table: RuntimeTable
    packages: PackageCatalog
    sources: ImageSourceIndex
    objects: ArtifactObjects
    ecr: EcrImages
    clock: Callable[[], datetime]

    def resolve(self, request: BuildRequest) -> dict[str, Any]:
        iid, version, profile = request.installation_id, request.version, request.profile
        model = self.table.get_model(iid)
        if model is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no installation {iid}")
        aset = self.table.get_artifact_set(iid, version, profile)
        if aset is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no ArtifactSet {version}/{profile} for {iid}")
        kind, _, _ = parse_source_key(model.source_key)
        package = load_for_source(self.packages, self.table, model.source_key, version)
        model_id = package.package.metadata.model_id
        now = self.clock()

        aset = self._adopt_earlier_set(aset, package, now)
        keys = sorted(set(request.image_keys) | set(aset.images))
        plans: list[ImagePlan] = []
        dlc: dict[str, ImageBuild] = {}
        for key in keys:
            plan, receipt = self._plan_image(package, aset, key, now)
            plans.append(plan)
            if receipt is not None:
                dlc[key] = receipt
        # A weightless package (the echo stubs) has no bundle: nothing is staged and the
        # ArtifactSet becomes ready on its images alone.
        bundle_required = bool(package.package.spec.weights)
        stage = bundle_required and not bundle_receipt_holds(
            self.objects,
            aset.bundle,
            package,
            installation_id=bundle_owner(aset.bundle, version, iid),
            version=version,
        )
        to_build = [p.image_key for p in plans if p.build]
        if to_build or stage or dlc:
            self.table.set_artifact_set_status(
                iid,
                version,
                profile,
                expected=(
                    ArtifactSetStatus.QUEUED,
                    ArtifactSetStatus.BUILDING,
                    ArtifactSetStatus.STAGING,
                    ArtifactSetStatus.FAILED,
                    ArtifactSetStatus.READY,
                ),
                to=ArtifactSetStatus.BUILDING if to_build else ArtifactSetStatus.STAGING,
                now=now,
                deadline_at=now + (BUILDING_DEADLINE if to_build else STAGING_DEADLINE),
                status_reason=(
                    f"building {', '.join(to_build)}" if to_build else "staging the bundle"
                ),
                image_statuses=dict.fromkeys(to_build, ImageBuildStatus.BUILDING),
            )
            for key, receipt in dlc.items():
                self.table.record_image_receipt(iid, version, profile, key, receipt, now=now)
        logger.info(
            "build resolved",
            extra={"run_id": request.run_id, "images": to_build, "stage_bundle": stage},
        )
        manifest_key, hub_token = "", False
        if stage and kind == SourceKind.HF:
            stored = self.table.get_hub_package(model.source_key, version)
            if stored is not None and stored.gated:
                token = self.table.get_hub_token()
                if token is None or token.status != HubTokenStatus.VALID:
                    raise StateError(
                        ErrorCode.HUB_TOKEN_UNAVAILABLE,
                        f"{model.source_key} is gated and the Hub import token is not valid; "
                        "set a valid token and retry",
                    )
                hub_token = True
            # A generated package is not in the build source: staging reads the manifest
            # this trusted step writes into the run's own scratch prefix.
            manifest_key = f"{staging_prefix(request.run_id)}manifest.json"
            self.objects.put_json(
                manifest_key, package.package.model_dump(mode="json", exclude_none=True)
            )
        return {
            "images": [p.model_dump(mode="json", by_alias=True) for p in plans],
            "stageBundle": stage,
            "modelId": model_id,
            "manifestKey": manifest_key,
            "hubToken": hub_token,
            "stagingComputeType": staging_compute_type(package),
            "bundleRequired": bundle_required,
        }

    def _adopt_earlier_set(
        self, aset: ArtifactSet, package: ValidatedModelPackage, now: datetime
    ) -> ArtifactSet:
        """Take the bundle and image receipts of an earlier installation of the same commit.

        Only when this set has no bundle yet and the earlier one's receipts still hold in S3,
        object by object (version ID and SHA-256), against this package's pins: the same check
        a fresh staging result passes. Anything else leaves the set to be built as usual.
        """
        donor_iid = aset.reuse_from
        if not donor_iid or aset.bundle.bundle_digest or not package.package.spec.weights:
            return aset
        iid, version, profile = aset.installation_id, aset.version, aset.profile
        donor = self.table.get_artifact_set(donor_iid, version, profile)
        if donor is None or not donor.bundle.bundle_digest:
            return aset
        owner = bundle_owner(donor.bundle, version, donor_iid)
        if not bundle_receipt_holds(
            self.objects, donor.bundle, package, installation_id=owner, version=version
        ):
            logger.info("earlier bundle no longer holds", extra={"donor": donor_iid})
            return aset
        try:
            self.table.record_bundle_receipt(iid, version, profile, donor.bundle, now=now)
            for key, image in donor.images.items():
                if key in aset.images and image.status == ImageBuildStatus.READY:
                    self.table.record_image_receipt(iid, version, profile, key, image, now=now)
        except StateError:
            logger.exception("adopting the earlier ArtifactSet failed", extra={"donor": donor_iid})
        logger.info(
            "adopted an earlier ArtifactSet", extra={"donor": donor_iid, "version": version}
        )
        return self.table.get_artifact_set(iid, version, profile) or aset

    def _plan_image(
        self, package: ValidatedModelPackage, aset: ArtifactSet, key: str, now: datetime
    ) -> tuple[ImagePlan, ImageBuild | None]:
        contract, arch = parse_image_key(key)
        source = next(
            (
                i
                for i in package.package.spec.images
                if (i.contract, i.architecture) == (contract, arch)
            ),
            None,
        )
        if source is None:
            raise StateError(
                ErrorCode.IMAGE_CONTRACT_MISMATCH, f"the package declares no image for {key}"
            )
        held = aset.images.get(key)
        if source.uri is not None:
            match = _DLC_URI.match(source.uri)
            if match is None or match.group("account") not in ALLOWED_DLC_ACCOUNTS:
                raise StateError(
                    ErrorCode.IMAGE_REGISTRY_REFUSED,
                    f"{source.uri} is not digest-pinned in an allowed DLC registry",
                )
            if held is not None and held.status == ImageBuildStatus.READY:
                return ImagePlan(imageKey=key, contract=contract, arch=arch, build=False), None
            source_hash = hashlib.sha256(source.uri.encode("utf-8")).hexdigest()
            receipt = ImageBuild(
                source_hash=source_hash,
                image_digest=match.group("digest"),
                image_uri=source.uri,
                status=ImageBuildStatus.READY,
                build_receipt=ImageBuildReceipt(
                    source_hash=source_hash,
                    image_digest=match.group("digest"),
                    image_uri=source.uri,
                    built_at=now,
                ),
            )
            return ImagePlan(imageKey=key, contract=contract, arch=arch, build=False), receipt
        assert source.ref is not None  # the manifest requires exactly one of ref and uri
        image_id, image_version = parse_image_ref(source.ref)
        source_hash = self.sources.source_hash(source.ref)
        tag = image_tag(image_id, image_version, contract, arch, source_hash)
        current = (
            held is not None
            and held.status == ImageBuildStatus.READY
            and held.build_receipt is not None
            and held.build_receipt.source_hash == source_hash
            and held.image_digest is not None
            and self.ecr.digest_for_tag(tag) == held.image_digest
        )
        return (
            ImagePlan(
                imageKey=key,
                contract=contract,
                arch=arch,
                imageId=image_id,
                imageVersion=image_version,
                sourceHash=source_hash,
                tag=tag,
                build=not current,
            ),
            None,
        )


_resolver: Resolver | None = None


def resolver() -> Resolver:
    global _resolver
    if _resolver is None:
        registry = load_registry()
        _resolver = Resolver(
            table=RuntimeTable(os.environ["MODELS_RUNTIME_TABLE_NAME"]),
            packages=DirectoryPackageCatalog(default_packages_root(), registry),
            sources=default_image_sources(),
            objects=ArtifactObjects(os.environ["MODELCTL_ARTIFACTS_BUCKET"]),
            ecr=EcrImages(os.environ["MODELCTL_IMAGES_REPOSITORY"]),
            clock=lambda: datetime.now(UTC),
        )
    return _resolver


@logger.inject_lambda_context(log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    return resolver().resolve(BuildRequest.from_event(event))

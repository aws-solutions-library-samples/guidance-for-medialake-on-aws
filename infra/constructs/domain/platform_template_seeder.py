"""CDK construct — seed the platform default pipeline templates.

Creates a CloudFormation Custom Resource (backed by a Python Lambda) that runs
at deploy time and registers every template listed in
``TemplatesService.HYDRATED_PIPELINE_TEMPLATES`` as a platform-scope internal
pipeline template in the Templates Service DynamoDB table and S3 artifacts
bucket.

Single source of truth: each template's canonical ``manifest.yaml`` (name,
description, category, tags, variables) and ``body.json`` (graph) under
``extensions/templates/resources/{kind}s/{template_id}/{version}/``. At synth time this
construct parses the manifests, copies the bodies into the seeder handler
package, and generates ``hydration-manifest.json`` — so the bundled Lambda
asset can never drift from the checked-in templates (they were hand-maintained
separately once and silently diverged).

The Lambda is layered with the ``domain-templates`` layer so its handler can
import ``from infra.repositories import TemplatesRepository`` and
``from infra.artifact_store import S3ArtifactStore`` at runtime.

"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

try:  # POSIX only; the fallback keeps the (already atomic) writes working.
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

import aws_cdk as cdk
import yaml  # type: ignore[import-untyped]
from aws_cdk import CustomResource, Duration, RemovalPolicy
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from constants import CloudWatch, LambdaLayers, TemplatesService
from constants import Lambda as LambdaConstants
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from template_sources import resource_dir, unmaintained_templates

# Repo-root-relative location of everything shipped (resources + packages). The
# per-kind layout under `resources/` lives in `template_sources`, which is also
# what the prompt and product-shot seeders resolve through — one copy of the rule.
_CATALOG_ROOT_PARTS = ("extensions", "templates")


@contextlib.contextmanager
def _bundle_lock(handler_path: Path) -> Iterator[None]:
    """Serialize synth-time bundling across processes.

    The bundle lives at a FIXED path inside the repo, so every process that
    synths this construct writes the same directory: the pytest-xdist workers
    (``infra/pyproject.toml`` runs ``-n auto``, and each worker synths the stack
    independently) and any two concurrent ``cdk synth`` runs in one checkout.
    Unsynchronized, they interleave mid-rewrite and die on a half-written tree
    (``Directory not empty`` from one process re-creating what another is
    deleting, or ``No such file or directory`` when a body vanishes underneath a
    reader).

    The lock lives in the system temp dir, not under ``handler_path``: that
    directory IS the Lambda asset, so a lock file there would change the asset
    hash and ship as part of the function.
    """
    if fcntl is None:  # pragma: no cover - non-POSIX
        yield
        return

    key = hashlib.sha256(str(handler_path.resolve()).encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"medialake-template-bundle-{key}.lock"
    with lock_path.open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _release_record_json(version_dir: Path) -> dict | None:
    """``release.yaml`` as a JSON-safe dict (dates → ISO strings), or None when absent.

    The seeder Lambda reads JSON only, so the record is converted at synth exactly
    like manifest.yaml → manifest.json.
    """
    path = version_dir / "release.yaml"
    if not path.is_file():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return json.loads(json.dumps(data, default=str))


def _staging_root(handler_path: Path) -> Path:
    """Scratch space for atomic writes — a SIBLING of the asset directory.

    Deliberately not inside ``handler_path``: that directory is the Lambda asset,
    and CDK stages it (walking every entry) outside the bundling lock. A temp file
    written there is visible to that walk for the instant before it is renamed,
    which surfaces as ``ENOENT ... .body.json.<pid>.tmp`` when staging tries to
    open a name another process has already renamed away. A sibling keeps the
    rename on the same filesystem, which ``os.replace`` requires.
    """
    return handler_path.parent / f".{handler_path.name}.staging"


def _atomic_write_bytes(target: Path, payload: bytes, staging_root: Path) -> None:
    """Publish ``payload`` at ``target`` as a single atomic rename.

    Readers (CDK asset staging, or a concurrent synth) therefore see either the
    previous complete file or the new one — never a partial write, and never a
    temp name. Identical content is left completely untouched, so the steady
    state of a repeated synth performs no writes at all.
    """
    if target.is_file() and target.read_bytes() == payload:
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    staging_root.mkdir(parents=True, exist_ok=True)
    tmp = staging_root / f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _prune_bundle(bundle_dir: Path, expected: set[Path]) -> None:
    """Remove bundled files the current registry did not produce.

    Also clears any ``.tmp`` residue left by a crashed earlier run, and prunes
    the directories that become empty (deepest first).
    """
    if not bundle_dir.is_dir():
        return
    for path in sorted(bundle_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        with contextlib.suppress(OSError):
            if path.is_file() and path not in expected:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()


@dataclass
class PlatformTemplateSeederProps:
    """Properties for PlatformTemplateSeeder construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix for naming (e.g., "ml2").
        python_version: Python version for domain-layer lookup (default "3.13").
        architecture: Lambda architecture (default "arm64").
        log_retention: CloudWatch log retention; uses default when None.
    """

    environment: str
    resource_prefix: str
    python_version: str = LambdaConstants.PYTHON_VERSION
    architecture: str = "arm64"
    log_retention: logs.RetentionDays | None = None


class PlatformTemplateSeeder(Construct):
    """Deploy-time seeder for the platform default pipeline templates.

    Creates:
    - A Python Lambda backed by the ``domain-templates`` layer.
    - IAM grants: DynamoDB read/write on the templates table, S3 PutObject on
      the artifacts bucket.
    - A CDK Provider framework wrapper + CustomResource to invoke the Lambda on
      Create and Update (idempotent: skips templates that already exist).

    The Lambda reads the synth-generated ``hydration-manifest.json`` and the
    bundled bodies under ``templates/{id}/{version}/body.json`` from its
    deployment package. The templates table name and artifacts bucket name are
    passed as CustomResource properties (resolved at deploy from SSM).
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PlatformTemplateSeederProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._stack = cdk.Stack.of(self)

        handler_path = (
            Path(__file__).parent.parent.parent / "custom_resources" / "seed_platform_templates"
        )

        # ── Synth-time bundling from the canonical extension sources ─────────
        self._hydrated_pipelines, bodies_hash = self._bundle_templates(handler_path)
        catalog_hash = self._bundle_catalog(handler_path)
        # One hash over both bundles: a catalog-only change must still re-run
        # the (idempotent) seeder CR on deploy.
        self._bundle_hash = hashlib.sha256(f"{bodies_hash}:{catalog_hash}".encode()).hexdigest()

        log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # ── Lambda ───────────────────────────────────────────────────────────
        fn_name = f"{props.resource_prefix}-{props.environment}-templates-seed-platform"

        seed_log_group = logs.LogGroup(
            self,
            "SeedLogGroup",
            log_group_name=f"/aws/lambda/{fn_name}",
            retention=log_retention,
            removal_policy=RemovalPolicy.DESTROY,
        )

        # Resolve the domain-templates layer ARN from SSM.
        domain_layer_ssm = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=props.resource_prefix,
            layer_name=TemplatesService.DOMAIN_LAYER,
            python_version=props.python_version,
            architecture=props.architecture,
            environment=props.environment,
        )
        domain_layer_arn = ssm.StringParameter.value_for_string_parameter(self, domain_layer_ssm)
        domain_layer = lambda_.LayerVersion.from_layer_version_arn(
            self, "DomainTemplatesLayer", domain_layer_arn
        )

        # The domain-templates layer is source-only; the templates domain code
        # depends on pydantic (Powertools layer) and shared_utilities — match the
        # templates-api's layer set so the seeder can import the repository/models.
        shared_utils_layer_ssm = LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=props.resource_prefix,
            layer_name="shared-utilities",
            python_version=props.python_version,
            architecture=props.architecture,
            environment=props.environment,
        )
        shared_utils_layer = lambda_.LayerVersion.from_layer_version_arn(
            self,
            "SharedUtilitiesLayer",
            ssm.StringParameter.value_for_string_parameter(self, shared_utils_layer_ssm),
        )
        powertools_layer = lambda_.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsLayer",
            LambdaConstants.powertools_layer_arn(cdk.Stack.of(self).region, props.architecture),
        )

        self._seed_fn = lambda_.Function(
            self,
            "SeedFn",
            function_name=fn_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            layers=[domain_layer, shared_utils_layer, powertools_layer],
            # Publishes every shipped release on a fresh environment (300+), and each
            # standalone publish now reads its predecessor's body to hold the release to
            # semver (TEMPLATE-035). Two minutes at 256 MB timed out on a fresh deploy of
            # <dev-account>; a Lambda-backed custom resource may run the full 15 minutes,
            # and the extra memory buys the CPU the YAML decode and contract diff need.
            timeout=Duration.minutes(15),
            memory_size=1024,
            description="Seeds the platform default pipeline templates at deploy time.",
            log_group=seed_log_group,
            environment={
                "POWERTOOLS_SERVICE_NAME": "templates-seed-platform",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        # ── IAM grants ───────────────────────────────────────────────────────

        # Templates DynamoDB table (name + ARN resolved from SSM).
        table_name_value = ssm.StringParameter.value_for_string_parameter(
            self,
            TemplatesService.SSMPaths.table_name(props.resource_prefix, props.environment),
        )
        table_arn_value = ssm.StringParameter.value_for_string_parameter(
            self,
            TemplatesService.SSMPaths.table_arn(props.resource_prefix, props.environment),
        )

        # Allow read/write on the table and its GSIs.
        self._seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                ],
                resources=[
                    table_arn_value,
                    f"{table_arn_value}/index/*",
                ],
            )
        )

        # Artifacts bucket (name resolved from SSM).
        artifacts_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            TemplatesService.SSMPaths.artifacts_bucket_name(
                props.resource_prefix, props.environment
            ),
        )
        self._seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject", "s3:HeadObject", "s3:GetObject"],
                resources=[
                    # The whole templates prefix, not only internal/: the catalog
                    # publish pass writes resource body snapshots and
                    # published manifests under resources/ and packages/ too.
                    f"arn:aws:s3:::{artifacts_bucket_name}/templates/*",
                ],
            )
        )
        # s3:ListBucket so a HeadObject on a not-yet-existing body returns 404
        # (S3 returns 403 Forbidden for a missing object when ListBucket is
        # absent) — the artifact store's immutability check relies on the 404 to
        # decide the body must be uploaded.
        self._seed_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{artifacts_bucket_name}"],
            )
        )

        # ── Provider + CustomResource ─────────────────────────────────────────
        provider = CustomResourceProvider(
            self,
            "SeedCRProvider",
            props=CustomResourceProviderProps(
                handler=self._seed_fn,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

        CustomResource(
            self,
            "SeedCR",
            service_token=provider.service_token,
            properties={
                "TableName": table_name_value,
                "ArtifactsBucketName": artifacts_bucket_name,
                # Changes whenever the hydrated template set or any body/manifest
                # changes — forces the (idempotent) seeder to re-run on deploy.
                "HydratedTemplates": [
                    f"{p['entry_id']}@{p['version']}" for p in self._hydrated_pipelines
                ],
                "BundleHash": self._bundle_hash,
            },
        )

    # ------------------------------------------------------------------
    # Synth-time bundling
    # ------------------------------------------------------------------

    def _bundle_templates(self, handler_path: Path) -> tuple[list[dict], str]:
        """Copy canonical bodies + generate hydration-manifest.json at synth.

        Reads ``TemplatesService.HYDRATED_PIPELINE_TEMPLATES``; for each entry
        parses ``manifest.yaml`` and copies ``body.json`` from
        ``extensions/templates/resources/{kind}s/{id}/{version}/`` into the handler
        asset directory. The generated files are gitignored — they are rebuilt
        on every synth so the bundle can never drift from the sources.

        Returns:
            A tuple of (hydrated pipeline entries for the instantiation CR,
            sha256 over the bundled content for CR change detection).
        """
        repo_root = Path(__file__).parent.parent.parent.parent

        bundle_dir = handler_path / "templates"

        with _bundle_lock(handler_path):
            return self._write_bundle(repo_root, handler_path, bundle_dir)

    def _write_bundle(
        self, repo_root: Path, handler_path: Path, bundle_dir: Path
    ) -> tuple[list[dict], str]:
        """Materialize the bundle. Callers must hold :func:`_bundle_lock`."""
        entries: list[dict] = []
        pipelines: list[dict] = []
        bundled: set[Path] = set()
        digest = hashlib.sha256()
        staging_root = _staging_root(handler_path)

        for template_id, version in TemplatesService.HYDRATED_PIPELINE_TEMPLATES:
            # Resolved by (id, version) rather than by a hardcoded `pipelines/`:
            # the pins do not name a kind, so locating them is the path module's
            # job and a resource that changes kind does not touch this list.
            source_dir = resource_dir(repo_root, template_id, version)
            manifest_path = source_dir / "manifest.yaml"
            body_path = source_dir / "body.json"
            if not manifest_path.is_file() or not body_path.is_file():
                raise FileNotFoundError(
                    f"Hydrated template {template_id}@{version} is missing "
                    f"manifest.yaml or body.json under {source_dir} — fix "
                    f"TemplatesService.HYDRATED_PIPELINE_TEMPLATES or add the files."
                )

            manifest = yaml.safe_load(manifest_path.read_text())
            metadata = manifest.get("metadata", {})
            spec = manifest.get("spec", {})

            # Template-declared variables → the FULL declaration per name, minus
            # the name (it is the map key). The former {name: default} flattening
            # dropped ``substitute_into`` (and type/required/description), so a
            # display-name variable froze onto every import plan as a BODY
            # variable and the create body carried the space-laden manifest
            # default — every hydrated pipeline create then died on PIPE_004 at
            # deploy. ``normalize_variable_decls`` accepts this map-of-decls
            # shape verbatim.
            variables: dict[str, dict] = {}
            display_name = metadata.get("name", template_id)
            for var in spec.get("variables", []) or []:
                name = var.get("name")
                if not name:
                    continue
                variables[name] = {k: v for k, v in var.items() if k != "name"}
            # The instantiated pipeline name is the manifest's own default, sent
            # through UNCHANGED.
            #
            # This used to be `str(pipeline_default).replace(" ", "-")`, and that
            # rewrite is why a defect in all ten shipped pipeline templates went
            # unnoticed: their defaults contained spaces, which POST /pipelines
            # refuses with PIPE_004, and hyphenating here meant the one caller
            # exercised at deploy was the one caller that did not use the value as
            # authored. A user import took the default verbatim and failed at the
            # pipeline — after the rest of the import had already been created.
            #
            # The manifests are fixed, so deploy and user import now send the same
            # bytes. Keeping the rewrite would re-hide the next such defect, so it
            # is gone rather than left as belt-and-braces:
            # ``test_the_shipped_defaults_need_no_rewriting_here`` asserts the two
            # agree, and the shipped-content gate asserts every default is legal.
            pipeline_name = (variables.get("pipeline_name") or {}).get("default", display_name)

            entries.append(
                {
                    "template_id": template_id,
                    "version": version,
                    "name": display_name,
                    "slug": metadata.get("standalone_resource_id", template_id),
                    "description": (metadata.get("description") or "").strip(),
                    "category": metadata.get("category", "pipeline"),
                    "tags": metadata.get("tags", []),
                    "variables": variables,
                    # Provenance for the TemplateVersion row (R3): from release.yaml.
                    "release": _release_record_json(source_dir),
                }
            )
            pipelines.append(
                {
                    "plane": "internal_template",
                    "entry_id": template_id,
                    "version": version,
                    # The instantiated pipeline's display name rides the template's
                    # own variable surface — no side-channel "name" field.
                    "variables": {"pipeline_name": pipeline_name},
                }
            )

            body_bytes = body_path.read_bytes()
            target = bundle_dir / template_id / version / "body.json"
            _atomic_write_bytes(target, body_bytes, staging_root)
            bundled.add(target)
            digest.update(f"{template_id}@{version}".encode())
            digest.update(body_bytes)

        # Drop bodies the registry no longer lists (a de-registered version must
        # not linger in the Lambda asset). Pruning only the unexpected paths is
        # what keeps this safe under concurrency: an expected body is never
        # transiently absent, unlike the blanket rmtree this replaces.
        _prune_bundle(bundle_dir, bundled)

        manifest_json = json.dumps({"templates": entries}, indent=2, sort_keys=True)
        _atomic_write_bytes(
            handler_path / "hydration-manifest.json",
            (manifest_json + "\n").encode(),
            staging_root,
        )
        digest.update(manifest_json.encode())

        with contextlib.suppress(OSError):
            shutil.rmtree(staging_root, ignore_errors=True)

        return pipelines, digest.hexdigest()

    def _bundle_catalog(self, handler_path: Path) -> str:
        """Bundle EVERY shipped manifest + body for the catalog publish pass (6.2).

        Walks ``extensions/templates/{resources,packages}/{id}/{version}/`` — the
        whole shipped library, not just the hydrated subset — converting each
        ``manifest.yaml`` to JSON (the Lambda carries no YAML parser; synth does)
        and copying each resource's declared body file verbatim. Generates
        ``catalog-manifest.json``, the index the seeder handler iterates.

        Also asserts, at synth, that every template the deployment intends to
        hydrate (``TemplatesService.HYDRATED_PIPELINE_TEMPLATES``) **declares
        itself hydration-fit** (``spec.hydration.auto``). The manifest marker is
        what the publish gates enforce the no-park rule against; the CDK constant
        is what the deploy instantiates. If the two disagree, the deploy would
        hydrate content that never promised to survive it — better to fail the
        synth than the deploy.

        Returns a sha256 over the bundled catalog for CR change detection.
        """
        with _bundle_lock(handler_path):
            return self._write_catalog_bundle(handler_path)

    def _write_catalog_bundle(self, handler_path: Path) -> str:
        """Materialize the catalog bundle. Callers must hold :func:`_bundle_lock`."""
        repo_root = Path(__file__).parent.parent.parent.parent
        catalog_root = repo_root.joinpath(*_CATALOG_ROOT_PARTS)

        bundle_dir = handler_path / "catalog"
        staging_root = _staging_root(handler_path)

        # Under the SAME lock, and with the same atomic writes + prune, as
        # `_write_bundle`. This used to be a blanket `rmtree` followed by
        # `write_text`, outside any lock — and `infra/pyproject.toml` runs pytest
        # with `-n auto`, so every xdist worker synths this construct concurrently
        # into one fixed in-repo path. The workers interleaved mid-rewrite and died
        # on `OSError: [Errno 66] Directory not empty:
        # .../seed_platform_templates/catalog/resources`, one process re-creating
        # what another was deleting. That is the exact failure `_bundle_lock` and
        # `_atomic_write_bytes` were written for; only this half never got them,
        # and it surfaced as soon as the catalog grew.
        entries: list[dict] = []
        bundled: set[Path] = set()
        digest = hashlib.sha256()
        hydration_markers: dict[tuple[str, str, str], bool] = {}
        # Templates kept in the repository but never published
        # (extensions/templates/unmaintained.yaml): skipping them here is what keeps
        # them out of every deployment's catalog, because the seeder publishes exactly
        # the entries this loop indexes. Hydration refuses them separately.
        unmaintained = unmaintained_templates(repo_root)

        # Resources sit under a kind folder (`resources/schemas/{id}/{version}`);
        # packages do not (`packages/{id}/{version}`), because there is one kind of
        # package. The bundle keeps the FLAT `{plane}/{id}/{version}` shape either
        # way — it is regenerated every synth and the handler reads the paths this
        # loop writes into catalog-manifest.json, so the source layout and the
        # bundle layout are free to differ.
        for plane_dir, kind, depth in (
            ("resources", "resource", "*/*/*"),
            ("packages", "package", "*/*"),
        ):
            root = catalog_root / plane_dir
            if not root.is_dir():
                continue
            for manifest_path in sorted(root.glob(f"{depth}/manifest.yaml")):
                version = manifest_path.parent.name
                entry_id = manifest_path.parent.parent.name
                if unmaintained.excludes(kind, entry_id):
                    continue
                manifest = yaml.safe_load(manifest_path.read_text())
                spec = manifest.get("spec", {})

                relative = Path(plane_dir) / entry_id / version
                target_dir = bundle_dir / relative
                manifest_json = json.dumps(manifest, indent=2, sort_keys=True)
                manifest_target = target_dir / "manifest.json"
                _atomic_write_bytes(manifest_target, (manifest_json + "\n").encode(), staging_root)
                bundled.add(manifest_target)
                digest.update(f"{kind}:{entry_id}@{version}".encode())
                digest.update(manifest_json.encode())

                entry: dict = {
                    "kind": kind,
                    "id": entry_id,
                    "version": version,
                    "manifest_path": str(relative / "manifest.json"),
                }
                hydration_markers[(kind, entry_id, version)] = bool(
                    (spec.get("hydration") or {}).get("auto", False)
                )
                if kind == "resource":
                    body_name = (spec.get("body") or {}).get("path", "")
                    body_path = manifest_path.parent / body_name
                    if not body_name or not body_path.is_file():
                        raise FileNotFoundError(
                            f"Shipped resource {entry_id}@{version} declares body "
                            f"{body_name!r} but the file is missing under "
                            f"{manifest_path.parent} — a resource cannot publish "
                            "without its body."
                        )
                    body_bytes = body_path.read_bytes()
                    body_target = target_dir / body_name
                    _atomic_write_bytes(body_target, body_bytes, staging_root)
                    bundled.add(body_target)
                    digest.update(body_bytes)
                    entry["body_path"] = str(relative / body_name)

                # Release record (R2) and artifact README (R7) ride in the same asset as the
                # body, so the seeder can publish provenance and documentation from source.
                release = _release_record_json(manifest_path.parent)
                if release is None:
                    raise FileNotFoundError(
                        f"Shipped {kind} {entry_id}@{version} has no release.yaml under "
                        f"{manifest_path.parent} — every version directory carries one (R2)."
                    )
                release_json = json.dumps(release, indent=2, sort_keys=True)
                release_target = target_dir / "release.json"
                _atomic_write_bytes(release_target, (release_json + "\n").encode(), staging_root)
                bundled.add(release_target)
                digest.update(release_json.encode())
                entry["release_path"] = str(relative / "release.json")
                readme_path = manifest_path.parent.parent / "README.md"
                if readme_path.is_file():
                    readme_bytes = readme_path.read_bytes()
                    readme_target = bundle_dir / Path(plane_dir) / entry_id / "README.md"
                    _atomic_write_bytes(readme_target, readme_bytes, staging_root)
                    bundled.add(readme_target)
                    digest.update(readme_bytes)
                    entry["readme_path"] = str(Path(plane_dir) / entry_id / "README.md")
                entries.append(entry)

        # Drop anything the current catalog no longer produces (a withdrawn resource
        # version must not linger in the Lambda asset). Prune only what the current catalog
        # did not produce, rather than deleting the tree first: an EXPECTED file is then
        # never transiently absent, which is what makes this concurrency-safe. A blanket
        # rmtree here made every shipped manifest transiently absent, so a concurrent synth
        # — two xdist workers, or a `cdk synth` alongside the suite — died with ENOENT while
        # walking a directory this process had just removed.
        _prune_bundle(bundle_dir, bundled)

        # The hydrated set is derived from the manifests (infra/hydration.py): a
        # version is selected only by `hydration.platform: true`, and the derivation
        # refuses `platform` without `auto`, so "pinned but unfit" cannot exist here.

        index_json = json.dumps({"entries": entries}, indent=2, sort_keys=True)
        _atomic_write_bytes(
            handler_path / "catalog-manifest.json",
            (index_json + "\n").encode(),
            staging_root,
        )
        digest.update(index_json.encode())

        with contextlib.suppress(OSError):
            shutil.rmtree(staging_root, ignore_errors=True)

        return digest.hexdigest()

    @property
    def seed_fn(self) -> lambda_.Function:
        """The seeder Lambda function."""
        return self._seed_fn

    @property
    def hydrated_pipelines(self) -> list[dict]:
        """Pipeline hydration entries: ``{plane, entry_id, version, variables}``."""
        return self._hydrated_pipelines

    @property
    def hydration_entries(self) -> list[dict]:
        """Every entry the deploy hydrates — prompts, pipelines, starter packs, views.

        The pipelines come from the bundled manifests (internal-template plane);
        the starter packs from ``TemplatesService.HYDRATED_STARTER_PACKS``
        (package plane, imported through the external catalog); the prompts and
        entity views from their own lists on the resource plane. The tenant is
        deliberately absent: the stack stamps it, because *which tenant* is the
        caller's parameter, not the content's property.
        """
        # Prompts FIRST. A hydrated pipeline binds its prompt by slug and only
        # dereferences it at execution, so creation order is not a hard dependency —
        # but a pipeline that can run before the prompt it names exists is a
        # confusing first experience, and the ordering costs nothing.
        prompts = [
            {
                "plane": "resource",
                "entry_id": entry_id,
                "version": version,
                "variables": {},
            }
            for entry_id, version in TemplatesService.HYDRATED_PROMPTS
        ]
        packs = [
            {
                "plane": "package",
                "entry_id": package_id,
                "version": version,
                "variables": {},
            }
            for package_id, version in TemplatesService.HYDRATED_STARTER_PACKS
        ]
        # Entity-view seeds hydrate on the **resource** plane, and LAST. The order
        # is load-bearing: `POST /entity-views` refuses a definition whose
        # `entityTypeId` is absent from the entities type-catalog projection
        # (ENTITYVIEW-002), and the projection is fed by entity-type schemas. The
        # import engine's dependency graph is per-entry, so cross-entry ordering
        # cannot be expressed with `depends_on` — it is the position in this list.
        entity_views = [
            {
                "plane": "resource",
                "entry_id": entry_id,
                "version": version,
                "variables": {},
            }
            for entry_id, version in TemplatesService.HYDRATED_ENTITY_VIEWS
        ]
        return [*prompts, *self._hydrated_pipelines, *packs, *entity_views]

    @property
    def bundle_hash(self) -> str:
        """sha256 over every bundled template body + the hydration manifest.

        Exposed so the *instantiation* custom resource can depend on template
        CONTENT, not just the declared version list. Without it, correcting a
        template body without bumping its version left the CR properties
        unchanged, so CloudFormation never re-ran hydration and the fix never
        reached the deployed pipelines.
        """
        return self._bundle_hash

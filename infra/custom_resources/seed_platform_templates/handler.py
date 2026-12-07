"""CloudFormation Custom Resource handler — seed the shipped template library.

Two seeding passes, both idempotent, both into the reserved ``TENANT#SYSTEM``
partition (one home, one write path for everything shipped in
``extensions/templates/``):

1. **Catalog publish** — every shipped manifest in the bundled
   ``catalog-manifest.json`` (standalone resources first, then packages) goes
   through the **same ordered publish gates** the IAM publish API runs
   (``infra.publisher.Publisher``): schema validity, structure, SemVer
   resolution, kind consistency, binding validity, hydration fitness, security
   scan. A release already in the catalog is skipped, never rewritten — a
   published version is immutable and re-running the seeder must not mutate it.

2. **Internal-template registration** — the auto-hydrated pipeline templates in
   ``hydration-manifest.json`` are additionally registered as SYSTEM internal
   templates, which is the plane deploy-time hydration imports from.

Seeding writes **catalog rows only**: nothing here creates a tenant runtime
resource. Instantiation is hydration's job, a separate custom resource with a
separate authority (the seeder cannot instantiate, the hydrator cannot
publish).

The bundle is generated at CDK synth time by the ``PlatformTemplateSeeder``
construct from the canonical sources under ``extensions/templates/`` — this
handler never hardcodes content identity.

Uses the ``domain-templates`` Lambda layer at runtime, so imports follow the
bare ``from infra.X`` / ``from domain.X`` convention used by all templates
service code.

6.2**
"""

import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from shared_utilities.release import ReleaseRecord, parse_release_record

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Generated at synth time by PlatformTemplateSeeder (never hand-edited).
_MANIFEST_PATH = Path(__file__).parent / "hydration-manifest.json"
_TEMPLATES_DIR = Path(__file__).parent / "templates"
_CATALOG_MANIFEST_PATH = Path(__file__).parent / "catalog-manifest.json"
_CATALOG_DIR = Path(__file__).parent / "catalog"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _release_record(entry: dict) -> ReleaseRecord:
    """The catalog entry's release record (bundled at synth as release.json, R2)."""

    path = _CATALOG_DIR / entry["release_path"]
    return parse_release_record(json.loads(path.read_text()), path=str(path))


def _readme(entry: dict) -> str:
    """The artifact-root README bundled at synth, or empty when the artifact has none."""
    rel = entry.get("readme_path")
    if not rel:
        return ""
    path = _CATALOG_DIR / rel
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _released_at_instant(release: dict) -> str:
    """``YYYY-MM-DD`` from a hydration entry's release dict, widened to the API instant."""
    day = str(release.get("released_at", ""))[:10]
    return f"{day}T00:00:00Z" if day else ""


#: CloudFormation truncates a custom-resource response beyond 4096 bytes to the
#: literal ``Response object is too long.`` — which replaces the real failure with
#: a message about the messenger. Leave generous headroom for the framework's own
#: envelope around the Reason field.
_MAX_FAILURE_REPORT_BYTES = 3000


def _bounded_failure_report(summary: str, failures: list[str]) -> str:
    """Aggregate failures into a report that survives the CFN response cap.

    Every failure is still in CloudWatch in full; this bounds only what rides the
    CloudFormation ``Reason``. Truncation says how much was cut, so a short report
    is distinguishable from a complete one.
    """
    report = f"{len(failures)} {summary}: " + "; ".join(failures)
    if len(report.encode("utf-8")) <= _MAX_FAILURE_REPORT_BYTES:
        return report
    clipped = report.encode("utf-8")[:_MAX_FAILURE_REPORT_BYTES].decode("utf-8", errors="ignore")
    return clipped + f" …[truncated; all {len(failures)} failures are in CloudWatch]"


def _load_hydration_manifest() -> list[dict]:
    """Load the synth-generated list of template metadata entries."""
    manifest = json.loads(_MANIFEST_PATH.read_text())
    templates = manifest.get("templates", [])
    if not templates:
        raise RuntimeError(
            "hydration-manifest.json contains no templates — the "
            "PlatformTemplateSeeder synth-time bundling must have failed."
        )
    return templates


def _load_body(template_id: str, version: str) -> bytes:
    return (_TEMPLATES_DIR / template_id / version / "body.json").read_bytes()


def _load_catalog_manifest() -> list[dict]:
    """Load the synth-generated index of every shipped manifest."""
    manifest = json.loads(_CATALOG_MANIFEST_PATH.read_text())
    entries = manifest.get("entries", [])
    if not entries:
        raise RuntimeError(
            "catalog-manifest.json contains no entries — the "
            "PlatformTemplateSeeder synth-time bundling must have failed."
        )
    return entries


class _NullSearch:
    """No-op search gateway for deploy-time publishing.

    The browse read model is owned by the DynamoDB stream projector, which sees
    every root write this publish makes — projecting here too would only race it.
    A reprojection (``{"action": "reproject"}``) rebuilds everything regardless.
    """

    def upsert(self, doc: dict) -> None:  # noqa: ARG002
        return None


def _build_publisher(table_name: str, bucket_name: str):
    """The same publish pipeline the IAM API uses, wired for the seeder."""
    from infra.artifact_store import S3ArtifactStore  # noqa: PLC0415
    from infra.publisher import Publisher  # noqa: PLC0415
    from infra.repositories import TemplatesRepository  # noqa: PLC0415

    return Publisher(
        TemplatesRepository(table_name),
        S3ArtifactStore(bucket_name),
        _NullSearch(),
        # Deploy-time seeding is not a runtime event source: consumers of
        # PackagePublished react to *new* content decisions, and a re-deploy
        # replaying 23 publish events on every environment would teach them that
        # the bus lies. The catalog rows and stream projections carry the state.
        event_publisher=lambda _event: None,
    )


def _publish_catalog(table_name: str, bucket_name: str) -> dict:
    """Publish every shipped manifest through the ordered gates (idempotent).

    Resources before packages, because the package gates read the referenced
    releases from the catalog (kind consistency, hydration fitness) — the same
    ordering CI must follow. A release that already exists is skipped entirely:
    published releases are immutable and the seeder must never mutate one.
    """
    from domain.manifests import parse_source_manifest  # noqa: PLC0415
    from infra.repositories import TemplatesRepository  # noqa: PLC0415

    publisher = _build_publisher(table_name, bucket_name)
    repo = TemplatesRepository(table_name)

    entries = _load_catalog_manifest()
    resources = [e for e in entries if e["kind"] == "resource"]
    packages = [e for e in entries if e["kind"] == "package"]

    published = 0
    skipped = 0
    drifted: list[str] = []
    failures: list[str] = []

    for entry in resources:
        ident = f"{entry['id']}@{entry['version']}"
        try:
            body = (_CATALOG_DIR / entry["body_path"]).read_bytes()
            existing = repo.get_standalone_release(entry["id"], entry["version"])
            if existing is not None:
                # Immutable once published — the seeder never rewrites. But a
                # SILENT skip hid a real authoring fault: content edited at a
                # version that already shipped never lands anywhere, and nothing
                # said so. Compare the body and name the drift, so the author
                # learns to cut a new version instead of wondering why a deploy
                # changed nothing.
                shipped = hashlib.sha256(body).hexdigest()
                if existing.checksum_sha256 and existing.checksum_sha256 != shipped:
                    drifted.append(ident)
                    logger.warning(
                        "Catalog release %s is already published with different content; "
                        "a published version is immutable, so the deploy tree's body was "
                        "NOT applied. Cut a new version to ship the change.",
                        ident,
                        extra={
                            "published_sha256": existing.checksum_sha256,
                            "deploy_tree_sha256": shipped,
                        },
                    )
                skipped += 1
                continue
            manifest = parse_source_manifest(
                json.loads((_CATALOG_DIR / entry["manifest_path"]).read_text())
            )
            release = _release_record(entry)
            publisher.publish_standalone_resource(
                manifest, body, release=release, readme_markdown=_readme(entry)
            )
            published += 1
            logger.info("Published resource %s", ident)
        except Exception as exc:  # noqa: BLE001
            logger.error("Publish resource %s FAILED: %s", ident, exc, exc_info=True)
            failures.append(f"{ident}: {exc}")

    for entry in packages:
        ident = f"{entry['id']}@{entry['version']}"
        try:
            if repo.get_package_release(entry["id"], entry["version"]) is not None:
                skipped += 1
                continue
            manifest = parse_source_manifest(
                json.loads((_CATALOG_DIR / entry["manifest_path"]).read_text())
            )
            available = {
                ref: {r.resource_version for r in repo.list_standalone_releases(ref)}
                for ref in {res.resource_ref for res in manifest.spec.resources}
            }
            publisher.publish_package(
                manifest,
                version=entry["version"],
                available_resources=available,
                release=_release_record(entry),
                readme_markdown=_readme(entry),
            )
            published += 1
            logger.info("Published package %s", ident)
        except Exception as exc:  # noqa: BLE001
            logger.error("Publish package %s FAILED: %s", ident, exc, exc_info=True)
            failures.append(f"{ident}: {exc}")

    if failures:
        raise RuntimeError(
            _bounded_failure_report("shipped manifest(s) failed to publish", failures)
        )
    return {"published": published, "skipped": skipped, "drifted": drifted}


def _seed_template(entry: dict, table_name: str, bucket_name: str) -> bool:
    """Register one platform pipeline template (idempotent).

    Steps:
    1. Check whether the template root already exists at this version — skip
       everything if so.
    2. Upload the body.json to S3 under the internal template path (skip if
       the immutable key already exists).
    3. Write the TemplateVersion record (skip if the version already exists).
    4. Upsert the template root with latest_version / current_version pointers.

    Args:
        entry: One hydration-manifest template entry (id, version, name, slug,
            description, category, tags, variables).
        table_name: Templates DynamoDB table name.
        bucket_name: Templates artifacts bucket name.

    Returns:
        True when the template was newly created, False when already present.
    """
    # Domain-layer imports (resolved at runtime via the domain-templates layer).
    from domain.manifests import ResourceKind  # noqa: PLC0415
    from domain.models import InternalTemplate, TemplateVersion  # noqa: PLC0415
    from domain.partitions import SYSTEM_TENANT_ID  # noqa: PLC0415
    from infra.artifact_store import S3ArtifactStore  # noqa: PLC0415
    from infra.repositories import TemplatesRepository  # noqa: PLC0415

    template_id = entry["template_id"]
    template_version = entry["version"]

    repo = TemplatesRepository(table_name)
    store = S3ArtifactStore(bucket_name)
    now = _utc_now()

    # ── 1. Check existing template root ──────────────────────────────────────
    existing = repo.get_internal_template(SYSTEM_TENANT_ID, template_id)
    if existing and existing.current_version == template_version:
        logger.info(
            "Template %s@%s already registered — nothing to do.",
            template_id,
            template_version,
        )
        return False

    # ── 2. Upload body to S3 (skip-if-exists via head_object in _exists) ────
    body_bytes = _load_body(template_id, template_version)
    body_key = store.internal_body_key(SYSTEM_TENANT_ID, template_id, template_version)

    try:
        store.put_bytes(
            body_key,
            body_bytes,
            content_type="application/json",
            immutable=True,  # raises ImmutableArtifactError if already present
        )
        logger.info("Uploaded body to s3://%s/%s", bucket_name, body_key)
    except Exception as exc:  # noqa: BLE001
        if "immutable" in str(exc).lower():
            logger.info("Body already present at %s — reusing.", body_key)
        else:
            raise

    # ── 3. Write TemplateVersion (immutable; ConditionalCheckFailed = already there)
    try:
        release = entry.get("release") or {}
        version_record = TemplateVersion(
            template_id=template_id,
            version=template_version,
            domain=ResourceKind.PIPELINE,
            body_s3_key=body_key,
            variables=entry.get("variables", {}),
            node_requirements=[],
            dependencies=[],
            is_breaking=bool(release.get("breaking", False)),
            release_notes=str(release.get("notes", "")),
            released_at=_released_at_instant(release),
            change_kind=str(release.get("change_kind", "")),
            created_by="cdk-seed",
            created_at=now,
        )
        repo.put_template_version(SYSTEM_TENANT_ID, version_record)
        logger.info("Wrote TemplateVersion %s@%s", template_id, template_version)
    except Exception as exc:  # noqa: BLE001
        if "immutable" in str(exc).lower():
            logger.info(
                "TemplateVersion %s@%s already exists — skipping.",
                template_id,
                template_version,
            )
        else:
            raise

    # ── 4. Upsert template root into the SYSTEM partition ───────────────────
    # Everything shipped in ``extensions/templates/`` is SYSTEM-owned by
    # provenance. ``scope`` is derived from that partition and
    # ``owner_tenant_id`` is its projection — neither is written here.
    template_root = InternalTemplate(
        template_id=template_id,
        name=entry["name"],
        slug=entry.get("slug", template_id),
        description=entry.get("description", ""),
        domain=ResourceKind.PIPELINE,
        category=entry.get("category", "pipeline"),
        tags=entry.get("tags", []),
        origin="internal",
        current_version=template_version,
        latest_version=template_version,
        draft_present=False,
        is_deleted=False,
        created_at=now,
        created_by="cdk-seed",
        updated_at=now,
        updated_by="cdk-seed",
    )
    repo.put_internal_template(SYSTEM_TENANT_ID, template_root)
    logger.info(
        "Upserted InternalTemplate root: id=%s partition=TENANT#%s domain=pipeline",
        template_id,
        SYSTEM_TENANT_ID,
    )
    return existing is None  # True = first-time creation


def handler(event: dict, context: object) -> dict:  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})

    table_name = props.get("TableName", os.environ.get("TEMPLATES_TABLE_NAME", ""))
    bucket_name = props.get("ArtifactsBucketName", os.environ.get("TEMPLATES_ARTIFACTS_BUCKET", ""))

    physical_resource_id = "seed-platform-templates"

    logger.info(
        "RequestType=%s table=%s bucket=%s",
        request_type,
        table_name,
        bucket_name,
    )

    if request_type in ("Create", "Update"):
        # Pass 1 — the whole shipped catalog through the ordered publish gates.
        catalog_outcome = _publish_catalog(table_name, bucket_name)
        logger.info(
            "Catalog publish complete: %d published, %d already present, %d drifted.",
            catalog_outcome["published"],
            catalog_outcome["skipped"],
            len(catalog_outcome["drifted"]),
        )

        # Pass 2 — the auto-hydrated pipelines as SYSTEM internal templates.
        # Collect failures so one bad template does not hide the others'
        # outcomes, then fail the CR if anything failed.
        failures: list[str] = []
        for entry in _load_hydration_manifest():
            ident = f"{entry['template_id']}@{entry['version']}"
            try:
                created = _seed_template(entry, table_name, bucket_name)
                logger.info("Seed %s: %s", ident, "created" if created else "already_exists")
            except Exception as exc:  # noqa: BLE001
                logger.error("Seed %s FAILED: %s", ident, exc, exc_info=True)
                failures.append(f"{ident}: {exc}")
        if failures:
            raise RuntimeError(_bounded_failure_report("template(s) failed to seed", failures))

    elif request_type == "Delete":
        # Retain — internal platform templates are not deleted on stack removal.
        logger.info("Delete request — platform templates are retained.")

    return {"PhysicalResourceId": physical_resource_id}

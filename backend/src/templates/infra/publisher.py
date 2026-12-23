"""Publish pipeline — compile a source manifest into an immutable release.

Shared orchestration used by the IAM publish API and the ``TemplateCatalogSeeder``
(lives in the domain layer so both the API Lambda and the seeder/worker can use
it). For each publish:

    validate manifest → (secret scan body) → resolve SemVer ranges → snapshot
    bodies + checksums to S3 (immutable) → write canonical metadata to DynamoDB
    (conditional, immutable) → project the OpenSearch browse doc → emit events

Re-publishing an existing release fails with ``TEMPLATE-010`` (immutability).

"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from domain.compat import assert_semver_honest, comparison_base
from domain.errors import InvalidManifestError
from domain.events import PackagePublished, StandaloneResourcePublished
from domain.logical_id_stability import assert_logical_ids_stable, predecessor_version
from domain.manifests import DependencyEdge as ManifestEdge
from domain.manifests import (
    PublishedDependency,
    PublishedPackageMetadata,
    PublishedPackageSpec,
    PublishedResolvedNode,
    PublishedResolvedResource,
    PublishedStandaloneMetadata,
    PublishedStandaloneResource,
    PublishedStandaloneSpec,
    PublishedTemplatePackage,
    ResolvedRefTarget,
    ResourceKind,
    ResourceSnapshot,
    SourceGit,
    StandaloneResourceSource,
    TemplatePackageSource,
    decode_resource_body,
    effective_required,
    normalize_variable_decls,
)
from domain.models import (
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
)
from domain.resource_refs import validate_resource_refs_declared
from domain.security_scan import SuppressionError, apply_suppressions, scan_findings
from domain.semver import resolve_range
from domain.validation import (
    assert_kind_matches,
    validate_binding_declarations,
    validate_body_variable_references,
    validate_display_name_variables_are_scoped,
    validate_hydration_declaration,
    validate_package_manifest,
    validate_skill_scope_ceiling,
    validate_standalone_manifest,
)
from infra.artifact_store import S3ArtifactStore
from infra.browse_docs import build_browse_doc
from infra.events import publish as publish_event
from infra.repositories import TemplatesRepository

from shared_utilities.release import ReleaseRecord

logger = Logger(child=True)

_CONTENT_TYPE_EXT = {"application/yaml": "yaml", "application/json": "json"}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class Publisher:
    """Compiles source manifests into immutable catalog releases."""

    def __init__(
        self,
        repository: TemplatesRepository,
        artifact_store: S3ArtifactStore,
        # Duck-typed (`.upsert(doc)`) rather than the gateway class: importing
        # the gateway imports opensearchpy, and the deploy-time seeder's Lambda
        # (which builds a Publisher with a no-op search) carries no such layer.
        search_gateway: Any,
        *,
        event_publisher: Callable[[Any], Any] = publish_event,
        now: Callable[[], str] = _utc_now,
    ) -> None:
        self.repo = repository
        self.artifacts = artifact_store
        self.search = search_gateway
        self._publish_event = event_publisher
        self._now = now

    # -- standalone resource ----------------------------------------------

    def _scan_gate(
        self, content: str | bytes, *, suppressions: Any, ref: str
    ) -> list[dict[str, str]]:
        """Run the security scan; block criticals; return the applied suppressions.

        A critical finding blocks publish unless the manifest carries a
        :class:`~domain.manifests.SecuritySuppression` for it — per finding name,
        with a recorded justification. The applied suppressions are returned so the
        caller persists them on the immutable release: the decision must be as
        durable and as reviewable as the content it covers.
        """
        try:
            blocking, applied = apply_suppressions(scan_findings(content), suppressions or ())
        except SuppressionError as exc:
            raise InvalidManifestError(f"{ref}: {exc}", field="security_suppressions") from exc
        if blocking:
            raise InvalidManifestError(
                f"security scan blocked publish of {ref}: "
                + ", ".join(finding.name for finding in blocking)
                + " — remove the credential, or suppress the finding with a recorded "
                "justification if it is provably not one"
            )
        for record in applied:
            # The suppression is also *audited at the moment it is honoured* — the
            # release record says what was suppressed, the log says when and by
            # which publish.
            logger.warning(
                "Security finding suppressed at publish",
                extra={"ref": ref, **record},
            )
        return applied

    @staticmethod
    def _decoded_body_for_lint(body: bytes, content_type: str | None = None) -> Any:
        """Decode a body for the variable-reference lint.

        JSON is walked as a structure so a reference inside a key is seen; anything
        else is linted as text. A body that is neither is still linted — as its raw
        string form — rather than skipped, because skipping would let a whole content
        type publish unchecked.

        Delegates to the shared decoder so **publish-time linting and import-time
        substitution cannot disagree about what a body is** — they did, and the
        disagreement made every prompt-kind resource unimportable.
        """
        return decode_resource_body(body, content_type)

    def publish_standalone_resource(
        self,
        manifest: StandaloneResourceSource,
        body: bytes,
        *,
        release: ReleaseRecord,
        readme_markdown: str = "",
    ) -> StandaloneResourceRecord:
        """Publish an immutable standalone-resource release from its source manifest + body.

        Gates run in a **declared order**: schema/declaration validity, then
        binding declaration validity, then the hydration fitness gate, then the
        body↔declaration lint, then the security scan last. The scan is last on
        purpose — a finding in a manifest that is malformed anyway should surface as
        the malformation, which is the thing the author must fix first.
        """
        ref = f"resource {manifest.metadata.standalone_resource_id!r}"
        validate_standalone_manifest(manifest)  # TEMPLATE-004 / TEMPLATE-015
        validate_hydration_declaration(
            hydration=manifest.spec.hydration,
            node_requirements=manifest.spec.node_requirements,
            variables=manifest.spec.variables,
            ref=ref,
            model_requirements=manifest.spec.model_requirements,
        )

        # Both directions of the body↔declaration relationship. Publish is the
        # last point at which the author is present: an undeclared reference makes the
        # resource permanently unimportable, and a declaration nothing references asks
        # a user for a value and then discards it.
        validate_body_variable_references(
            self._decoded_body_for_lint(body, manifest.spec.body.content_type),
            manifest.spec.variables,
            ref=ref,
        )

        # Cross-resource references (TEMPLATE-004). Every `{{ref:X}}` the body makes
        # must be declared by one of the resource's own dependencies (`ref: X`), because
        # that declaration is what an import pulls in to satisfy it. Without one the
        # resource could never resolve the reference, alone or in a package.
        validate_resource_refs_declared(
            self._decoded_body_for_lint(body, manifest.spec.body.content_type),
            [dep.ref for dep in manifest.spec.dependencies if dep.ref],
            ref=ref,
        )

        # Shipped skills are additionally held to the provisioning scope ceiling
        #: they land enabled, so their scopes must be bounded at publish —
        # the last moment the author is present and the first moment the refusal
        # is all-or-nothing.
        if manifest.metadata.kind == ResourceKind.SKILL:
            validate_skill_scope_ceiling(
                self._decoded_body_for_lint(body, manifest.spec.body.content_type), ref=ref
            )

        suppressed = self._scan_gate(
            body, suppressions=manifest.spec.security_suppressions, ref=ref
        )

        # Semver honesty, last of the content gates: a consumer's declared range is the
        # promise shared resources are upgraded under, so a non-major release may not
        # break its predecessor (TEMPLATE-035).
        waived = self._compatibility_gate(manifest, body, release=release, ref=ref)

        meta = manifest.metadata
        version = manifest.spec.declared_version
        ext = _CONTENT_TYPE_EXT.get(manifest.spec.body.content_type, "txt")

        body_key, checksum = self.artifacts.write_resource_body(
            meta.standalone_resource_id,
            version,
            body,
            content_type=manifest.spec.body.content_type,
            ext=ext,
        )

        published = PublishedStandaloneResource(
            metadata=PublishedStandaloneMetadata(
                standalone_resource_id=meta.standalone_resource_id,
                resource_version=version,
                kind=meta.kind,
                variant=meta.variant,
                released_at=release.released_at_instant(),
                source_git=SourceGit(repo_url=manifest.spec.source.repo_url),
            ),
            spec=PublishedStandaloneSpec(
                snapshot=ResourceSnapshot(
                    content_type=manifest.spec.body.content_type,
                    body_s3_key=body_key,
                    checksum_sha256=checksum,
                ),
                variables=manifest.spec.variables,
                dependencies=[
                    PublishedDependency(
                        type=dep.type,
                        target=dep.target,
                        version_range=dep.version_range,
                        ref=dep.ref,
                    )
                    for dep in manifest.spec.dependencies
                ],
                model_requirements=manifest.spec.model_requirements,
            ),
        )
        self.artifacts.put_json(
            self.artifacts.resource_manifest_key(meta.standalone_resource_id, version),
            published.model_dump(mode="json", by_alias=True, exclude_none=True),
            immutable=True,
        )

        record = StandaloneResourceRecord(
            standalone_resource_id=meta.standalone_resource_id,
            resource_version=version,
            name=meta.name,
            kind=meta.kind,
            variant=meta.variant,
            description=meta.description,
            category=meta.category,
            tags=meta.tags,
            snapshot_s3_key=body_key,
            content_type=manifest.spec.body.content_type,
            checksum_sha256=checksum,
            # Keyed the way the planner reads them (`import_plan._collect_edges` and
            # the plan loader read ``target``). This used to write
            # ``standalone_resource_id``, so every stored standalone dependency read
            # back as a dependency on nothing, and the declared range was dropped.
            dependency_targets=[
                {
                    "target": dep.target,
                    "type": dep.type,
                    "version_range": dep.version_range,
                    "ref": dep.ref,
                }
                for dep in manifest.spec.dependencies
            ],
            # The per-node structure the import engine parks on, plus its
            # flattening into the browse facet. One declaration, two projections —
            # rather than asking the author to state the same fact twice and letting the
            # two drift.
            node_requirements=manifest.spec.node_requirements,
            model_requirements=manifest.spec.model_requirements,
            required_integrations=sorted(
                {
                    binding.provider
                    for requirement in manifest.spec.node_requirements
                    for binding in requirement.integration_bindings or ()
                    if binding.provider
                }
            ),
            variables=manifest.spec.variables,
            released_at=release.released_at_instant(),
            release_notes=release.notes,
            change_kind=release.change_kind.value,
            breaking=release.breaking,
            security_suppressions_applied=suppressed,
            compatibility_waivers_applied=waived,
        )
        self.repo.put_standalone_release(record)  # TEMPLATE-010

        root = StandaloneResourceRoot(
            standalone_resource_id=meta.standalone_resource_id,
            name=meta.name,
            kind=meta.kind,
            description=meta.description,
            category=meta.category,
            tags=meta.tags,
            latest_release_version=version,
            latest_released_at=record.released_at,
            readme_markdown=readme_markdown,
            # The browse doc projects the *root*, so the facet has to be here as well
            # as on the release. Same derivation, one declaration — the author states
            # the requirement once, per node, and both projections come from it.
            required_integrations=record.required_integrations,
            # The variable half of the same question. Derived, not read off `required`:
            # a declaration with no default is required whether or not it says so.
            required_variables=sorted(
                decl.name for decl in manifest.spec.variables if effective_required(decl)
            ),
            created_at=self._now(),
            updated_at=self._now(),
        )
        root = self._carry_governance(
            self.repo.get_standalone_root(meta.standalone_resource_id), root
        )
        self.repo.put_standalone_root(root)
        self._project(root, "StandaloneResourceRoot")

        self._publish_event(
            StandaloneResourcePublished(
                standalone_resource_id=meta.standalone_resource_id,
                resource_version=version,
                kind=meta.kind.value,
            )
        )
        return record

    def _compatibility_gate(
        self,
        manifest: StandaloneResourceSource,
        body: bytes,
        *,
        release: ReleaseRecord,
        ref: str,
    ) -> list[dict[str, str]]:
        """Refuse a non-major release that breaks its predecessor; return applied waivers.

        The predecessor is the highest published version below this one on the same
        compatibility line (:func:`domain.compat.comparison_base`). A first release of a
        line has nothing to be judged against and may change anything.
        """
        meta = manifest.metadata
        version = manifest.spec.declared_version
        base_version = comparison_base(
            version,
            [
                r.resource_version
                for r in self.repo.list_standalone_releases(meta.standalone_resource_id)
            ],
        )
        if base_version is None:
            return []
        base = self.repo.get_standalone_release(meta.standalone_resource_id, base_version)
        if base is None or not base.snapshot_s3_key:
            # Nothing to compare against — the same leniency `predecessor_version` takes
            # with a damaged row: it must not make an unrelated publish impossible.
            logger.warning(
                "No predecessor body to judge semver against",
                extra={"ref": ref, "base_version": base_version},
            )
            return []
        old_body = decode_resource_body(
            self.artifacts.get_bytes(base.snapshot_s3_key), base.content_type or None
        )
        reasons = {w.change: w.reason for w in manifest.spec.compatibility_waivers}
        waived = assert_semver_honest(
            kind=meta.kind.value,
            ref=ref,
            version=version,
            base_version=base_version,
            old_body=old_body,
            new_body=self._decoded_body_for_lint(body, manifest.spec.body.content_type),
            declared_breaking=bool(release.breaking),
            waivers=reasons,
        )
        applied = [
            {"change": c.code, "detail": c.detail, "reason": reasons[c.code]} for c in waived
        ]
        for record in applied:
            logger.warning("Breaking change waived at publish", extra={"ref": ref, **record})
        return applied

    # -- package -----------------------------------------------------------

    def publish_package(
        self,
        manifest: TemplatePackageSource,
        *,
        version: str,
        available_resources: Mapping[str, AbstractSet[str]],
        release: ReleaseRecord,
        source_commit_sha: str | None = None,
        readme_markdown: str = "",
    ) -> PackageRelease:
        """Publish an immutable package release; resolves resource SemVer ranges.

        The gates run in a fixed order: schema/structure (ids, acyclicity,
        ceiling), **logical-id stability against the predecessor release**, SemVer
        range resolution, snapshot-and-kind consistency, binding declaration
        validity, the hydration fitness gate, then the security scan. Ordering is
        part of the contract — the first failing gate names the error, so a manifest
        that is wrong twice is reported at the fault the author must fix first, not
        at whichever check happened to run first.

        The stability gate sits second, directly after the structural one it depends
        on (it assumes logical ids are unique, which ``TEMPLATE-005`` establishes)
        and before resolution, because "you renamed the join key" is a fact about
        *identity* and an author reading a range-resolution failure first would fix
        the wrong thing.
        """
        validate_package_manifest(manifest, available_resources)  # 004/005/006/008
        self._assert_logical_ids_stable(manifest, version)  # TEMPLATE-029

        # SemVer range resolution (TEMPLATE-007). The resolved exact version is
        # written into the release record below and never re-resolved afterwards —
        # imports read the pinned version, so a later resource publish cannot
        # retroactively change what this release means.
        resolved: list[ResolvedResource] = []
        resource_counts: dict[str, int] = {}
        for resource in manifest.spec.resources:
            resolved_version = resolve_range(
                resource.version_range, available_resources[resource.resource_ref]
            )  # TEMPLATE-007
            resolved.append(
                ResolvedResource(
                    resource_logical_id=resource.logical_id,
                    kind=resource.kind,
                    standalone_resource_id=resource.resource_ref,
                    resource_version=resolved_version,
                    declared_version_range=resource.version_range,
                )
            )
            resource_counts[resource.kind.value] = resource_counts.get(resource.kind.value, 0) + 1

        # Snapshot and kind consistency (TEMPLATE-009): what the package *declares*
        # each reference to be must match what the referenced release *is*. A kind
        # mismatch discovered at import time is a create call routed to the wrong
        # destination service; here it costs a refusal while the author is present.
        resolved_releases = {}
        for entry in resolved:
            release_record = self.repo.get_standalone_release(
                entry.standalone_resource_id, entry.resource_version
            )
            if release_record is None:
                raise InvalidManifestError(
                    f"resolved release {entry.standalone_resource_id}@{entry.resource_version} "
                    "is not in the catalog — publish the resource before the package"
                )
            assert_kind_matches(entry.kind, release_record.kind, ref=entry.resource_logical_id)
            resolved_releases[entry.resource_logical_id] = release_record

        # Binding declaration validity (TEMPLATE-015).
        validate_binding_declarations(manifest.spec.node_requirements)

        # Cross-resource reference validity (TEMPLATE-004). A resource body may point
        # at a SIBLING by plan logical id — the target's real id does not exist until
        # the import mints it. A resource's own dependencies declare the names it uses
        # (`ref:`), and the standalone publish already holds the body to them; here the
        # package's logical ids are added, and a member that names a package resource
        # under a different id than the package does is refused, because its body would
        # then reference an id the job never creates.
        declared_logical_ids = [entry.resource_logical_id for entry in resolved]
        logical_id_by_source = {
            entry.standalone_resource_id: entry.resource_logical_id for entry in resolved
        }
        for logical_id, release_record in resolved_releases.items():
            for dep in release_record.dependency_targets or ():
                dep_ref = dep.get("ref")
                member_logical_id = logical_id_by_source.get(str(dep.get("target") or ""))
                if member_logical_id is None:
                    # Not shipped by the package: the plan loader pulls it in under its
                    # ref, so a reference to that name resolves.
                    if dep_ref:
                        declared_logical_ids.append(str(dep_ref))
                elif dep_ref and dep_ref != member_logical_id:
                    raise InvalidManifestError(
                        f"package {manifest.metadata.package_id!r} resource {logical_id!r} "
                        f"refers to {dep.get('target')!r} as {dep_ref!r}, but the package "
                        f"names it {member_logical_id!r}; use one logical id for it",
                        field="resources",
                    )
        for logical_id, release_record in resolved_releases.items():
            if not release_record.snapshot_s3_key:
                continue
            validate_resource_refs_declared(
                decode_resource_body(
                    self.artifacts.get_bytes(release_record.snapshot_s3_key),
                    release_record.content_type or None,
                ),
                declared_logical_ids,
                ref=(
                    f"package {manifest.metadata.package_id!r} resource {logical_id!r} "
                    f"({release_record.standalone_resource_id}@{release_record.resource_version})"
                ),
            )

        # Display-name variable scoping (TEMPLATE-004). Placed here because it needs the
        # resolved releases in hand — the declarations live on the resources, not on the
        # package — and before the hydration gate, because "this package cannot name its
        # own resources" is a fact about the package regardless of how it is imported.
        validate_display_name_variables_are_scoped(
            {
                logical_id: release_record.variables
                for logical_id, release_record in resolved_releases.items()
            },
            ref=f"package {manifest.metadata.package_id!r}",
        )

        # Auto-hydration fitness (TEMPLATE-004): a package hydrated at deploy must
        # be importable with nobody present — no bindings anywhere in it, and no
        # default-less variable on any resolved resource. The referenced releases'
        # own declarations count, because they are what the import plan will read.
        validate_hydration_declaration(
            hydration=manifest.spec.hydration,
            node_requirements=manifest.spec.node_requirements,
            variables=(),
            ref=f"package {manifest.metadata.package_id!r}",
            model_requirements=manifest.spec.model_requirements,
        )
        if manifest.spec.hydration.auto:
            for logical_id, release_record in resolved_releases.items():
                validate_hydration_declaration(
                    hydration=manifest.spec.hydration,
                    node_requirements=release_record.node_requirements,
                    variables=release_record.variables,
                    model_requirements=release_record.model_requirements,
                    ref=(
                        f"package {manifest.metadata.package_id!r} resource {logical_id!r} "
                        f"({release_record.standalone_resource_id}@{release_record.resource_version})"
                    ),
                )

        # Security scan, last. Packages embed no bodies, but the manifest
        # itself can carry a credential — in a default, a description, a tag.
        suppressed = self._scan_gate(
            json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
            suppressions=manifest.spec.security_suppressions,
            ref=f"package {manifest.metadata.package_id!r}",
        )

        edges = [
            (resource.logical_id, dep.target, dep.type)
            for resource in manifest.spec.resources
            for dep in resource.dependencies
        ]
        required_integrations = sorted(
            {
                binding.provider
                for req in manifest.spec.node_requirements
                for binding in req.integration_bindings
            }
        )
        declared_node_ranges = {
            req.logical_node_ref: req.version_range for req in manifest.spec.node_requirements
        }
        # What an import of this package will ask for: the union over the RESOLVED
        # resources' own declarations, which is where variables live — a package
        # declares none of its own. Derived requiredness, so a no-default declaration
        # counts whether or not it says ``required``.
        required_variables = sorted(
            {
                decl.name
                for release_record in resolved_releases.values()
                for decl in normalize_variable_decls(release_record.variables)
                if effective_required(decl)
            }
        )
        availability = manifest.spec.availability
        package_id = manifest.metadata.package_id
        now = self._now()
        released_at = release.released_at_instant()
        manifest_key = self.artifacts.package_manifest_key(package_id, version)

        published = PublishedTemplatePackage(
            metadata=PublishedPackageMetadata(
                package_id=package_id,
                package_release_version=version,
                released_at=released_at,
                source_git=SourceGit(
                    repo_url=manifest.spec.source.repo_url, commit_sha=source_commit_sha
                ),
            ),
            spec=PublishedPackageSpec(
                availability=availability,
                resolved_resources=[
                    PublishedResolvedResource(
                        logical_id=r.resource_logical_id,
                        kind=r.kind,
                        declared_range=r.declared_version_range,
                        resource_ref=ResolvedRefTarget(
                            standalone_resource_id=r.standalone_resource_id,
                            resource_version=r.resource_version,
                            release_manifest_s3_key=self.artifacts.resource_manifest_key(
                                r.standalone_resource_id, r.resource_version
                            ),
                        ),
                    )
                    for r in resolved
                ],
                resolved_nodes=[
                    PublishedResolvedNode(
                        logical_node_ref=req.logical_node_ref,
                        node_type=req.node_type,
                        declared_range=req.version_range,
                        integration_bindings=req.integration_bindings,
                    )
                    for req in manifest.spec.node_requirements
                ],
                dependency_edges=[
                    ManifestEdge.model_validate({"from": f, "to": t, "type": typ})
                    for f, t, typ in edges
                ],
            ),
        )
        manifest_doc = published.model_dump(mode="json", by_alias=True, exclude_none=True)
        # Checksummed over the *canonical* serialization (sorted keys, no spacing
        # variance) so the same release always attests the same digest — the
        # manifest is immutable, so a digest that depended on dict ordering would
        # be a provenance field that changed without the content changing.
        manifest_checksum = hashlib.sha256(
            json.dumps(manifest_doc, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.artifacts.put_json(manifest_key, manifest_doc, immutable=True)
        self.artifacts.put_json(
            self.artifacts.package_dependency_graph_key(package_id, version),
            {"edges": [{"from": f, "to": t, "type": typ} for f, t, typ in edges]},
            immutable=True,
        )

        package_release = PackageRelease(
            package_id=package_id,
            package_release_version=version,
            artifact_bucket=self.artifacts.bucket_name,
            artifact_prefix=f"templates/packages/{package_id}/releases/{version}/",
            manifest_s3_key=manifest_key,
            source_repo_url=manifest.spec.source.repo_url,
            source_commit_sha=source_commit_sha or release.source_commit_sha,
            resolved_resources=resolved,
            declared_node_version_ranges=declared_node_ranges,
            node_requirements=manifest.spec.node_requirements,
            model_requirements=manifest.spec.model_requirements,
            required_integrations=required_integrations,
            resource_counts=resource_counts,
            allowed_regions=availability.allowed_regions,
            required_capabilities=availability.required_capabilities,
            min_platform_version=availability.min_platform_version,
            # Carried, not dropped: the import engine needs the policy the manifest
            # declared, and until now it was parsed and discarded.
            import_policy_mode=manifest.spec.import_policy.mode,
            activation_policy=manifest.spec.import_policy.activation,
            released_at=released_at,
            release_notes=release.notes,
            change_kind=release.change_kind.value,
            breaking=release.breaking,
            manifest_checksum_sha256=manifest_checksum,
            security_suppressions_applied=suppressed,
        )
        self.repo.put_package_release(package_release)  # TEMPLATE-010
        for r in resolved:
            self.repo.put_resource_ref(package_id, version, r)
        for from_id, to_id, edge_type in edges:
            self.repo.put_dependency_edge(package_id, version, from_id, to_id, edge_type)

        root = Package(
            package_id=package_id,
            name=manifest.metadata.name,
            description=manifest.metadata.description,
            category=manifest.metadata.category,
            tags=manifest.metadata.tags,
            publisher=manifest.metadata.publisher,
            latest_release_version=version,
            latest_released_at=released_at,
            readme_markdown=readme_markdown,
            resource_counts=resource_counts,
            allowed_regions=availability.allowed_regions,
            required_capabilities=availability.required_capabilities,
            required_integrations=required_integrations,
            # The union over the RESOLVED resources, because that is what an import of
            # this package will ask for — the package declares no variables of its own.
            required_variables=required_variables,
            created_at=now,
            updated_at=now,
        )
        root = self._carry_governance(self.repo.get_package(package_id), root)
        self.repo.put_package(root)
        self.repo.set_latest_release(package_id, version)
        self._project(root, "Package")

        self._publish_event(
            PackagePublished(package_id=package_id, package_release_version=version)
        )
        return package_release

    # -- helpers -----------------------------------------------------------

    def _assert_logical_ids_stable(self, manifest: TemplatePackageSource, version: str) -> None:
        """Hold this release's logical ids to its predecessor's (``TEMPLATE-029``).

        The update planner joins a tenant's live resource to a resource in a newer
        release by ``resource_logical_id`` and has no other candidate key
        (:mod:`domain.logical_id_stability` explains why). Publish is the only moment
        that key can be defended: the author is present, the refusal costs an edit,
        and nothing has shipped. Once a release with a silently renamed id is
        published it is immutable, so the orphaning it causes is permanent for every
        tenant that updates through it.

        A first release has no predecessor and is unconstrained.
        """
        package_id = manifest.metadata.package_id
        published = [
            release.package_release_version
            for release in self.repo.list_package_releases(package_id)
        ]
        prior_version = predecessor_version(version, published)
        if prior_version is None:
            return
        prior = self.repo.get_package_release(package_id, prior_version)
        if prior is None:  # pragma: no cover — the version came from the same listing
            return
        assert_logical_ids_stable(
            package_id=package_id,
            version=version,
            prior_version=prior_version,
            prior_logical_ids=[entry.resource_logical_id for entry in prior.resolved_resources],
            resources=manifest.spec.resources,
            removed=manifest.spec.removed_resources,
        )

    @staticmethod
    def _carry_governance(existing: Any, root: Any) -> Any:
        """Preserve runtime-authored governance across a re-publish.

        A root record has two kinds of field and only one of them comes from the
        manifest. Name, description, tags, resource counts and environment
        requirements are *content* — the manifest is their source of truth and a
        re-publish should overwrite them. Publication state, availability state and
        per-tenant targeting are **runtime-authored**: an admin wrote them through
        the availability API and no manifest, seeder or hydration pass can
        regenerate them (AC: "no seeder can regenerate it").

        Building the root from the manifest alone therefore resets every one of them
        to its default on every re-publish — and content is re-published routinely,
        on each seed and each version. The failure is silent and it fails *open*: an
        entry deliberately withheld from a tenant becomes visible to that tenant the
        next time the content ships, which is the non-disclosure rule broken by a
        deployment step nobody associates with visibility.

        ``created_at`` is carried for the same reason in a smaller way — the first
        publish is when the entry came into existence, and a later one should not
        claim to be it.
        """
        if existing is None:
            return root
        carried: dict[str, Any] = {
            "publication_state": existing.publication_state,
            "availability_state": existing.availability_state,
            "tenant_availability": existing.tenant_availability,
        }
        if existing.created_at:
            carried["created_at"] = existing.created_at
        return root.model_copy(update=carried)

    def _project(self, root: Any, entity_type: str) -> None:
        item = {"entity_type": entity_type, **root.model_dump(mode="json", exclude_none=True)}
        doc = build_browse_doc(item)
        if doc is not None:
            self.search.upsert(doc)


def build_publisher() -> Publisher:
    """Wire a Publisher from environment configuration (real AWS adapters).

    The gateway import is deliberately lazy: this factory runs only in the API
    Lambda (which carries the opensearch-client layer), while the *module* is
    also imported by the deploy-time seeder, which does not.
    """
    from infra.search_gateway import TemplatesSearchGateway  # noqa: PLC0415

    table_name = os.environ["TEMPLATES_TABLE_NAME"]
    bucket = os.environ["TEMPLATES_ARTIFACTS_BUCKET"]
    index = os.environ.get("TEMPLATES_SEARCH_INDEX", "ml-templates")
    return Publisher(
        TemplatesRepository(table_name),
        S3ArtifactStore(bucket),
        TemplatesSearchGateway(index_name=index),
    )

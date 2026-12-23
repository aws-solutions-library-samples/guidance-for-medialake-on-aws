"""Prompt Service v3 business logic — pure orchestration layer.

Coordinates the repository and the Schema gateway (injected) and publishes domain
events. Pure Python: imports ``domain.*`` and ``shared_utilities`` only — never
``infra`` or ``api`` (adapters are injected; AGENTS.md B1).

The paths that matter:

**Publish** freezes the draft into an immutable **semantic** version. Order
is deliberate: shape → reported validation → schema expansion → cost gate →
**bump computation** against the latest version → write. The author may
raise the computed bump, never lower it.

**Resolve** turns a reference (exact version, label, range, or nothing) into a
version: ``version`` → ``labels[label]`` → ``latestByMajor[range major]`` →
``^<latest major>``. It runs inside compile, so a new minor or patch reaches the
next run.

**Compile** renders content into the provider-agnostic IR. It never selects a
destination, never names a provider field and never calls a model.

**Bindings** are the Prompts service's own record of which pipeline nodes use a
prompt: written synchronously by the binding-validate call a
pipeline save already makes, removed when a pipeline delete is accepted, and read
by archive and label delete so neither depends on the Pipelines service.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from domain.compatibility import CompatibilityResult, compute_bump, signature_digest
from domain.errors import (
    AmbiguousPromptReferenceError,
    ImportOnlyFieldError,
    InsufficientBumpError,
    InvalidSlugError,
    LabelInUseError,
    LabelMoveNeedsConfirmationError,
    LabelNotFoundError,
    LabelReadOnlyError,
    LimitExceededError,
    MajorPublishNeedsPersonError,
    NoMatchingVersionError,
    OutputContractError,
    PromptArchivedError,
    PromptNotFoundError,
    PromptReferencedError,
    PromptSlugExistsError,
    RestoreWindowExpiredError,
    SystemPromptReadOnlyError,
    TemplateSyntaxError,
    VersionImmutableError,
    VersionNotFoundError,
)
from domain.events import (
    PromptArchived,
    PromptCompiled,
    PromptCreated,
    PromptLabelMoved,
    PromptRestored,
    PromptUpdated,
    PromptVersionPublished,
)
from domain.models import (
    LATEST_LABEL,
    Binding,
    BindingValidation,
    CompileResult,
    Derived,
    Draft,
    DraftValidation,
    PromptContent,
    PromptMetadata,
    PromptStatus,
    PromptType,
    ResolvedOutput,
    SchemaRef,
    SegmentationBlock,
    Settings,
    ValidationIssue,
    Version,
    get_current_timestamp,
)
from domain.naming import disambiguate_slug, is_valid_slug, slugify
from domain.renderer import render
from domain.segment_binding import (
    derive_segment_json_schema,
    expand_bound_definition,
    is_bound,
)
from domain.segmentation import (
    apply_video_coverage,
    derive_transcript_json_schema,
    is_transcript_contract,
)
from domain.ulid import new_ulid
from domain.update_availability import compute_prompt_update_availability
from domain.validation import (
    DEFAULT_MAX_PASS_COUNT,
    MAX_LABELS,
    MAX_PROMPTS_PER_TENANT,
    MAX_VERSIONS_PER_PROMPT,
    FlagReader,
    apply_cost_gate,
    derive_needs,
    find_unsubstituted_refs,
    is_reserved_label,
    validate_content,
    validate_label_name,
    validate_shape,
)
from domain.versions import (
    SemVer,
    bump_version,
    compare_bumps,
    latest_by_major,
    parse_range,
)

from shared_utilities.events import publish_event

logger = Logger(child=True)

_RESTORE_WINDOW_DAYS = 90


class PromptService:
    """Orchestrates prompt lifecycle, publishing, resolution and IR compilation."""

    def __init__(
        self,
        repository: Any,
        *,
        schema_gateway: Any = None,
        flag_reader: FlagReader | None = None,
        event_publisher: Callable[[Any], None] | None = None,
        max_pass_count: int = DEFAULT_MAX_PASS_COUNT,
    ) -> None:
        self.repository = repository
        self.schema_gateway = schema_gateway
        self.flag_reader = flag_reader
        #: Records the event through the outbox when wired; ``publish_event`` otherwise.
        self.event_publisher = event_publisher or publish_event
        self.max_pass_count = max_pass_count

    @property
    def tenant_id(self) -> str:
        return self.repository.tenant_id

    # ------------------------------------------------------------- CRUD
    def create_prompt(
        self,
        *,
        name: str,
        description: str,
        tags: list[str],
        team_id: str | None,
        draft_content: dict[str, Any] | None,
        user_id: str,
        slug: str | None = None,
        prompt_type: str | None = None,
        source_template_id: str | None = None,
        source_template_version: str | None = None,
    ) -> PromptMetadata:
        """Create a prompt with an editable draft (no published version yet).

                ``slug`` is the prompt's stable reference, claimed in the create transaction
        . An **authored** slug is taken verbatim and refused if held
                (PROMPTS-026); a **derived** slug (from ``name``) is disambiguated instead.
        """
        existing, _ = self.repository.list_prompts(page_size=MAX_PROMPTS_PER_TENANT + 1)
        if len(existing) >= MAX_PROMPTS_PER_TENANT:
            raise LimitExceededError(f"Tenant prompt limit of {MAX_PROMPTS_PER_TENANT} reached")

        if slug is not None:
            if not is_valid_slug(slug):
                raise InvalidSlugError(slug)
            if self.repository.slug_exists(slug):
                raise PromptSlugExistsError(slug)
        else:
            slug = self._derive_free_slug(name)

        content = dict(draft_content or {})
        if prompt_type is not None:
            content["prompt_type"] = prompt_type
        prompt_id = new_ulid()
        timestamp = get_current_timestamp()
        draft = self._build_draft(prompt_id, content, base_version=None, user_id=user_id)
        if _has_content(draft):
            validate_shape(draft)

        meta = PromptMetadata(
            prompt_id=prompt_id,
            tenant_id=self.tenant_id,
            name=name,
            slug=slug,
            description=description,
            prompt_type=draft.prompt_type,
            tags=tags,
            derived=self._derived(draft),
            team_id=team_id,
            status=PromptStatus.ACTIVE,
            owner=user_id,
            source_template_id=source_template_id,
            source_template_version=source_template_version,
            created_at=timestamp,
            created_by=user_id,
            updated_at=timestamp,
            updated_by=user_id,
        )
        created = self.repository.create_prompt(meta, draft)
        self._publish(
            PromptCreated(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                name=name,
                prompt_type=draft.prompt_type.value,
                team_id=team_id,
                created_by=user_id,
            )
        )
        return created

    def get_prompt(self, prompt_id: str) -> PromptMetadata:
        meta = self.repository.get_meta(prompt_id)
        if meta is None:
            raise PromptNotFoundError(prompt_id)
        return meta

    def resolve_prompt_id(self, ref: str) -> str:
        """The prompt id a *reference* names — a prompt id or a slug.

        Id first (a template-seeded prompt's id is itself a slug), then the slug
        marker. A read never writes: the marker is claimed at create.
        """
        if self.repository.get_meta(ref) is not None:
            return ref
        by_marker = self.repository.get_prompt_id_by_slug(ref)
        if by_marker is not None:
            return by_marker
        if not is_valid_slug(ref):
            raise PromptNotFoundError(ref)
        prompts, _ = self.repository.list_prompts(
            filters={"include_archived": True}, page_size=MAX_PROMPTS_PER_TENANT + 1
        )
        matches = [p.prompt_id for p in prompts if p.slug == ref]
        if not matches:
            raise PromptNotFoundError(ref)
        if len(matches) > 1:
            raise AmbiguousPromptReferenceError(ref, sorted(matches))
        return matches[0]

    def _derive_free_slug(self, name: str) -> str:
        return disambiguate_slug(slugify(name), self.repository.slug_exists)

    def list_prompts(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sort: str = "updatedAt",
        page_size: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[PromptMetadata], str | None]:
        return self.repository.list_prompts(
            filters=filters, sort=sort, page_size=page_size, cursor=cursor
        )

    def update_metadata(
        self, prompt_id: str, updates: dict[str, Any], user_id: str
    ) -> PromptMetadata:
        """Apply a partial update to catalog metadata only (never content)."""
        meta = self._get_mutable(prompt_id)
        new_name = updates.pop("name", None)
        if new_name is not None and new_name != meta.name:
            self.repository.rename(meta, new_name, user_id)
            # The slug is a reference and freezes at first publish; before then it
            # follows the name.
            if meta.latest_version is None:
                new_slug = self._derive_free_slug(new_name)
                if new_slug != meta.slug:
                    self.repository.reslug(prompt_id, meta.slug, new_slug, user_id)
        if updates:
            self.repository.update_meta(prompt_id, updates, user_id)
        result = self.get_prompt(prompt_id)
        changed = list(updates.keys()) + (["name"] if new_name else [])
        self._publish(
            PromptUpdated(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                updated_fields=changed,
                updated_by=user_id,
            )
        )
        return result

    def name_history(self, prompt_id: str) -> list[dict[str, Any]]:
        self.get_prompt(prompt_id)
        return self.repository.list_name_history(prompt_id)

    def duplicate_prompt(
        self, prompt_id: str, user_id: str, *, new_name: str, version: str | None = None
    ) -> PromptMetadata:
        """Create a new prompt whose draft copies a version (default: the latest) or the draft."""
        source = self.get_prompt(prompt_id)
        content_source: PromptContent | None
        target = version or source.latest_version
        if target:
            content_source = self.repository.get_version(prompt_id, target)
            if content_source is None:
                raise VersionNotFoundError(prompt_id, target)
        else:
            content_source = self.repository.get_draft(prompt_id)
        content = self._content_payload(content_source) if content_source else {}
        return self.create_prompt(
            name=new_name,
            description=source.description,
            tags=list(source.tags),
            team_id=None,
            draft_content=content,
            user_id=user_id,
        )

    # ------------------------------------------------------------- draft
    def get_draft(self, prompt_id: str) -> Draft:
        self.get_prompt(prompt_id)
        draft = self.repository.get_draft(prompt_id)
        if draft is None:
            return self._build_draft(prompt_id, {}, base_version=None, user_id="")
        return draft

    def update_draft(
        self,
        prompt_id: str,
        content: dict[str, Any],
        user_id: str,
        *,
        expected_updated_at: str | None,
    ) -> tuple[Draft, DraftValidation]:
        """Replace the draft content, returning the saved draft and validation.

        Shape errors that make the draft unrepresentable are raised; softer findings
        (an undeclared variable) come back in the ``DraftValidation`` so an author can
        save work in progress. The prompt type is fixed at creation.
        """
        meta = self._get_mutable(prompt_id)
        if meta.archived:
            raise PromptArchivedError(prompt_id)
        existing = self.repository.get_draft(prompt_id)
        base_version = existing.base_version if existing else meta.latest_version
        payload = dict(content)
        payload["prompt_type"] = meta.prompt_type.value
        draft = self._build_draft(prompt_id, payload, base_version=base_version, user_id=user_id)
        validate_shape(draft)
        saved = self.repository.put_draft(prompt_id, draft, expected_updated_at=expected_updated_at)
        if meta.latest_version is None:
            # Keep the catalog facets in step with the draft while unpublished.
            self.repository.update_meta(
                prompt_id, {"derived": self._derived(saved).model_dump(mode="json")}, user_id
            )
        return saved, self.validate_content(saved)

    def validate_draft(self, prompt_id: str) -> DraftValidation:
        return self.validate_content(self.get_draft(prompt_id))

    def compile_draft(self, prompt_id: str, values: dict[str, Any]) -> CompileResult:
        """Preview-compile the current draft (no persistence, no gates)."""
        meta = self.get_prompt(prompt_id)
        draft = self.get_draft(prompt_id)
        result = self._compile_content(draft, values, version=None, draft=True)
        result.name, result.slug = meta.name, meta.slug
        return result

    def compile_inline(self, content: dict[str, Any], values: dict[str, Any]) -> CompileResult:
        """Compile content that lives in a pipeline node, never in the catalog."""
        inline = PromptContent.model_validate(content)
        if inline.prompt_type != PromptType.STANDARD:
            raise OutputContractError("Only standard prompts may be inline")
        validate_shape(inline)
        report = self.validate_content(inline)
        if not report.valid:
            raise TemplateSyntaxError(report.errors[0].message)
        return self._compile_content(inline, values, version=None, draft=True, prompt_id="")

    # ------------------------------------------------------------- versions
    def list_versions(self, prompt_id: str) -> list[Version]:
        self.get_prompt(prompt_id)
        return self.repository.list_versions(prompt_id)

    def get_version(self, prompt_id: str, version: str) -> Version:
        self.get_prompt(prompt_id)
        v = self.repository.get_version(prompt_id, version)
        if v is None:
            raise VersionNotFoundError(prompt_id, version)
        return v

    def preview_publish(self, prompt_id: str) -> dict[str, Any]:
        """The computed bump, the signature diff and the bindings on older majors."""
        meta = self.get_prompt(prompt_id)
        draft = self.get_draft(prompt_id)
        previous = (
            self.repository.get_version(prompt_id, meta.latest_version)
            if meta.latest_version
            else None
        )
        result = compute_bump(previous, self._expand_schema_bindings(draft, for_publish=False))
        next_version = bump_version(meta.latest_version, result.bump)
        older = (
            self._bindings_on_older_majors(prompt_id, SemVer.parse(next_version).major)
            if result.bump == "major"
            else []
        )
        return {
            "bump": result.bump,
            "next_version": next_version,
            "changes": [c.to_dict() for c in result.changes],
            "bindings_on_older_majors": [b.model_dump(mode="json") for b in older],
            "labels": dict(meta.labels),
        }

    def publish_version(
        self,
        prompt_id: str,
        user_id: str,
        *,
        release_notes: str = "",
        bump: str | None = None,
        move_labels: list[str] | None = None,
        version: str | None = None,
        source_template_version: str | None = None,
        from_templates_destination: bool = False,
        is_person: bool = True,
    ) -> Version:
        """Freeze the current draft into the next immutable semantic version.

        ``bump`` may raise the computed bump, never lower it (PROMPTS-035). ``version``
        is the import-only override the Templates destination sends; anyone
        else gets PROMPTS-039. A service principal alone may not publish a major
        (PROMPTS-040).
        """
        meta = self._get_mutable(prompt_id)
        if meta.archived:
            raise PromptArchivedError(prompt_id)
        draft = self.get_draft(prompt_id)
        if version is not None and not from_templates_destination:
            raise ImportOnlyFieldError()

        validate_shape(draft)
        report = self.validate_content(draft)
        if not report.valid:
            raise TemplateSyntaxError(report.errors[0].message)

        expanded = self._expand_schema_bindings(draft, for_publish=True)
        apply_cost_gate(expanded, threshold=self.max_pass_count)
        self._resolve_all_schemas(expanded)

        previous = (
            self.repository.get_version(prompt_id, meta.latest_version)
            if meta.latest_version
            else None
        )
        computed = compute_bump(previous, expanded)
        chosen = computed.bump
        if bump is not None:
            if compare_bumps(bump, computed.bump) < 0:  # type: ignore[arg-type]
                raise InsufficientBumpError(bump, computed.bump)
            chosen = bump  # type: ignore[assignment]
        if version is not None:
            self._check_import_version(meta, version, computed)
            next_version = str(SemVer.parse(version))
            chosen = _bump_between(meta.latest_version, next_version)
        else:
            next_version = bump_version(meta.latest_version, chosen)
        if chosen == "major" and not is_person and previous is not None:
            raise MajorPublishNeedsPersonError()

        versions = [v.version for v in self.repository.list_versions(prompt_id)]
        if len(versions) >= MAX_VERSIONS_PER_PROMPT:
            raise LimitExceededError(f"Prompt version limit of {MAX_VERSIONS_PER_PROMPT} reached")
        if next_version in versions:
            raise VersionImmutableError(f"Version {next_version} already exists")

        timestamp = get_current_timestamp()
        new_version = Version(
            prompt_id=prompt_id,
            tenant_id=self.tenant_id,
            version=next_version,
            bump=chosen,
            name=meta.name,
            slug=meta.slug,
            release_notes=release_notes,
            published_at=timestamp,
            published_by=user_id,
            source_template_version=source_template_version,
            **self._content_payload(expanded),
        )
        new_version.content_digest = content_digest(new_version)
        new_version.signature_digest = signature_digest(new_version)

        labels = dict(meta.labels)
        by_major = latest_by_major([*versions, next_version])
        newest = max(SemVer.parse(v) for v in [*versions, next_version])
        labels[LATEST_LABEL] = str(newest)
        for label in move_labels or []:
            if is_reserved_label(label):
                raise LabelReadOnlyError(label)
            validate_label_name(label)
            if label not in labels and len([n for n in labels if n != LATEST_LABEL]) >= MAX_LABELS:
                raise LimitExceededError(f"Prompt label limit of {MAX_LABELS} reached")
            labels[label] = next_version

        rebased_draft = self._build_draft(
            prompt_id, self._content_payload(draft), base_version=next_version, user_id=user_id
        )
        derived = self._derived(expanded).model_dump(mode="json")
        published = self.repository.publish_version(
            meta,
            new_version,
            rebased_draft,
            labels=labels,
            latest_by_major=by_major,
            derived=derived,
        )
        updates: dict[str, Any] = {}
        if source_template_version is not None:
            updates["source_template_version"] = source_template_version
        if updates:
            self.repository.update_meta(prompt_id, updates, user_id)

        needs = derive_needs(expanded)
        self._publish(
            PromptVersionPublished(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                version=next_version,
                bump=chosen,
                prompt_type=expanded.prompt_type.value,
                produces=expanded.produces.value,
                input_modalities=[m.value for m in needs.input_modalities],
                pass_count=needs.pass_count,
                published_by=user_id,
                name=meta.name,
                content_digest=new_version.content_digest,
                source_template_version=source_template_version,
            )
        )
        for label in move_labels or []:
            self._publish(
                PromptLabelMoved(
                    prompt_id=prompt_id,
                    tenant_id=self.tenant_id,
                    label=label,
                    previous_version=meta.labels.get(label),
                    new_version=next_version,
                    performed_by=user_id,
                )
            )
        return published

    @staticmethod
    def _check_import_version(
        meta: PromptMetadata, version: str, computed: CompatibilityResult
    ) -> None:
        """A template's version must honour the computed bump (gate G9 agreement)."""
        target = SemVer.parse(version)
        if meta.latest_version is None:
            return
        current = SemVer.parse(meta.latest_version)
        if target <= current:
            raise VersionImmutableError(
                f"Template version {version} is not above the prompt's {meta.latest_version}"
            )
        actual = _bump_between(meta.latest_version, str(target))
        if compare_bumps(actual, computed.bump) < 0:
            raise InsufficientBumpError(actual, computed.bump)

    # ------------------------------------------------------------- labels
    def list_labels(self, prompt_id: str) -> dict[str, str]:
        return self.get_prompt(prompt_id).labels

    def set_label(
        self,
        prompt_id: str,
        label: str,
        version: str,
        user_id: str,
        *,
        confirm: bool = False,
    ) -> PromptMetadata:
        """Create or move a label. Moving one that bindings use needs ``confirm``."""
        meta = self._get_mutable(prompt_id)
        if is_reserved_label(label):
            raise LabelReadOnlyError(label)
        validate_label_name(label)
        custom = [n for n in meta.labels if n != LATEST_LABEL]
        if label not in meta.labels and len(custom) >= MAX_LABELS:
            raise LimitExceededError(f"Prompt label limit of {MAX_LABELS} reached")
        if self.repository.get_version(prompt_id, version) is None:
            raise VersionNotFoundError(prompt_id, version)
        previous = meta.labels.get(label)
        if previous is not None and previous != version and not confirm:
            using = [
                b.binding_id for b in self.repository.list_bindings(prompt_id) if b.label == label
            ]
            if using:
                raise LabelMoveNeedsConfirmationError(label, using)
        updated = self.repository.set_label(prompt_id, label, version, user_id)
        self._publish(
            PromptLabelMoved(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                label=label,
                previous_version=previous,
                new_version=version,
                performed_by=user_id,
            )
        )
        return updated

    def delete_label(self, prompt_id: str, label: str, user_id: str) -> PromptMetadata:
        meta = self._get_mutable(prompt_id)
        if is_reserved_label(label):
            raise LabelReadOnlyError(label)
        if label not in meta.labels:
            raise LabelNotFoundError(prompt_id, label)
        using = [b.binding_id for b in self.repository.list_bindings(prompt_id) if b.label == label]
        if using:
            raise LabelInUseError(label, using)
        previous = meta.labels.get(label)
        updated = self.repository.delete_label(prompt_id, label, user_id)
        self._publish(
            PromptLabelMoved(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                label=label,
                previous_version=previous,
                new_version=None,
                performed_by=user_id,
            )
        )
        return updated

    # ------------------------------------------------------------- resolution
    def resolve_version(
        self,
        meta: PromptMetadata,
        *,
        version: str | None = None,
        label: str | None = None,
        range_: str | None = None,
    ) -> str:
        """The exact version a reference names: version → label → range → default."""
        if version is not None:
            exact = str(SemVer.parse(version))
            if self.repository.get_version(meta.prompt_id, exact) is None:
                raise VersionNotFoundError(meta.prompt_id, exact)
            return exact
        if label is not None:
            found = meta.labels.get(label)
            if found is None:
                raise LabelNotFoundError(meta.prompt_id, label)
            return found
        if meta.latest_version is None:
            raise NoMatchingVersionError(meta.prompt_id, range_ or "latest")
        if range_ is not None:
            major = parse_range(range_)
            found = meta.latest_by_major.get(str(major))
            if found is None:
                raise NoMatchingVersionError(meta.prompt_id, range_)
            return found
        newest_major = str(SemVer.parse(meta.latest_version).major)
        return meta.latest_by_major.get(newest_major, meta.latest_version)

    # ------------------------------------------------------------- compile
    def compile(
        self,
        prompt_id: str,
        *,
        values: dict[str, Any],
        version: str | None = None,
        label: str | None = None,
        range_: str | None = None,
        requested_by: str = "",
    ) -> CompileResult:
        """Resolve the reference fresh and render a published version into IR."""
        meta = self.get_prompt(prompt_id)
        if meta.archived:
            raise PromptArchivedError(prompt_id)
        resolved_version = self.resolve_version(meta, version=version, label=label, range_=range_)
        resolved = self.repository.get_version(prompt_id, resolved_version)
        if resolved is None:
            raise VersionNotFoundError(prompt_id, resolved_version)
        result = self._compile_content(resolved, values, version=resolved_version, draft=False)
        result.label, result.range = label, range_
        result.name, result.slug = meta.name, meta.slug
        self._publish(
            PromptCompiled(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                version=resolved_version,
                label=label,
                estimated_tokens=result.estimated_tokens,
                requested_by=requested_by,
            )
        )
        return result

    # ------------------------------------------------------------- bindings
    def validate_bindings(
        self,
        prompt_id: str,
        *,
        variable_names: list[str],
        version: str | None = None,
        label: str | None = None,
        range_: str | None = None,
        binding: dict[str, Any] | None = None,
        model: dict[str, Any] | None = None,
    ) -> BindingValidation:
        """Check a consumer's variable NAMES against the prompt's declaration.

        When ``binding`` names the pipeline and node, the ``BINDING#`` row is written
        here, synchronously. A prompt with no published version is validated
        against the draft and reported as such.
        """
        meta = self.get_prompt(prompt_id)
        if meta.archived:
            raise PromptArchivedError(prompt_id)

        content: PromptContent
        resolved_version: str | None = None
        resolved_against = "version"
        if meta.latest_version is not None:
            resolved_version = self.resolve_version(
                meta, version=version, label=label, range_=range_
            )
            found = self.repository.get_version(prompt_id, resolved_version)
            if found is None:
                raise VersionNotFoundError(prompt_id, resolved_version)
            content = found
        else:
            content = self.get_draft(prompt_id)
            resolved_against = "draft"

        supplied = set(variable_names)
        top_level = [v for v in content.variables if "." not in v.name]
        declared = {v.name for v in top_level}
        required = {v.name for v in top_level if v.required and v.default is None}
        availability = compute_prompt_update_availability(
            range_=range_,
            label=label,
            pinned_version=version,
            labels=meta.labels,
            latest_version=meta.latest_version,
        )

        if binding is not None and binding.get("pipeline_id") and binding.get("node_id"):
            self.repository.put_binding(
                Binding(
                    prompt_id=prompt_id,
                    pipeline_id=str(binding["pipeline_id"]),
                    node_id=str(binding["node_id"]),
                    pipeline_name=str(binding.get("pipeline_name") or ""),
                    prompt_ref=str(binding.get("prompt_ref") or prompt_id),
                    range=range_,
                    label=label,
                    version=version,
                    model=model or None,
                    updated_at=get_current_timestamp(),
                )
            )

        return BindingValidation(
            prompt_id=prompt_id,
            slug=meta.slug,
            version=resolved_version,
            label=label,
            range=range_,
            resolved_against=resolved_against,
            prompt_type=content.prompt_type,
            produces=content.produces,
            variables=list(content.variables),
            unknown_variables=sorted(supplied - declared),
            missing_required_variables=sorted(required - supplied),
            needs=derive_needs(content),
            recommended=content.recommended,
            output=content.output,
            update_available=availability.state.value == "update_available",
        )

    def followers_of_alias(self, alias: str) -> tuple[list[PromptMetadata], list[Binding]]:
        """Prompts whose latest version recommends ``alias`` and bindings whose node runs
        on it: what an alias change must be fit-checked against."""
        prompts: list[PromptMetadata] = []
        bindings: list[Binding] = []
        metas, _ = self.repository.list_prompts(page_size=1000)
        for meta in metas:
            if meta.archived or meta.latest_version is None:
                continue
            version = self.repository.get_version(meta.prompt_id, meta.latest_version)
            recommended = version.recommended if version else None
            if recommended and recommended.model and recommended.model.alias == alias:
                prompts.append(meta)
            for binding in self.repository.list_bindings(meta.prompt_id):
                ref = binding.model or {}
                if alias in (ref.get("alias"), ref.get("alias_id"), ref.get("aliasId")):
                    bindings.append(binding)
        return prompts, bindings

    def list_bindings(self, prompt_id: str) -> list[Binding]:
        self.get_prompt(prompt_id)
        return self.repository.list_bindings(prompt_id)

    def remove_pipeline_bindings(self, prompt_id: str, pipeline_id: str) -> int:
        """A pipeline delete was accepted: drop its rows on this prompt."""
        self.get_prompt(prompt_id)
        return self.repository.delete_pipeline_bindings(prompt_id, pipeline_id)

    def _bindings_on_older_majors(self, prompt_id: str, next_major: int) -> list[Binding]:
        older: list[Binding] = []
        for b in self.repository.list_bindings(prompt_id):
            if (
                b.range is not None
                and parse_range(b.range) < next_major
                or b.version is not None
                and SemVer.parse(b.version).major < next_major
                or b.label is not None
            ):
                older.append(b)
        return older

    # ------------------------------------------------------------- archive
    def archive_prompt(self, prompt_id: str, user_id: str) -> PromptMetadata:
        """Archive (soft-delete) the prompt unless pipeline bindings reference it."""
        meta = self._get_mutable(prompt_id)
        if meta.archived:
            return meta
        referencing = sorted(
            {b.pipeline_name or b.pipeline_id for b in self.repository.list_bindings(prompt_id)}
        )
        if referencing:
            raise PromptReferencedError(prompt_id, referencing)
        purge_at = (
            (datetime.now(UTC) + timedelta(days=_RESTORE_WINDOW_DAYS))
            .isoformat()
            .replace("+00:00", "Z")
        )
        updated = self.repository.update_meta(
            prompt_id,
            {
                "status": PromptStatus.ARCHIVED.value,
                "deleted_at": get_current_timestamp(),
                "deleted_by": user_id,
                "scheduled_purge_at": purge_at,
            },
            user_id,
        )
        self._publish(
            PromptArchived(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                team_id=meta.team_id,
                archived_by=user_id,
            )
        )
        return updated

    def restore_prompt(self, prompt_id: str, user_id: str) -> PromptMetadata:
        meta = self.get_prompt(prompt_id)
        if not meta.archived:
            return meta
        if meta.scheduled_purge_at:
            try:
                purge = datetime.fromisoformat(meta.scheduled_purge_at.replace("Z", "+00:00"))
                if datetime.now(UTC) > purge:
                    raise RestoreWindowExpiredError(prompt_id)
            except ValueError:
                pass
        updated = self.repository.update_meta(
            prompt_id,
            {
                "status": PromptStatus.ACTIVE.value,
                "deleted_at": None,
                "deleted_by": None,
                "scheduled_purge_at": None,
            },
            user_id,
        )
        self._publish(
            PromptRestored(prompt_id=prompt_id, tenant_id=self.tenant_id, restored_by=user_id)
        )
        return updated

    # ------------------------------------------------------------- validation
    def validate_content(self, content: PromptContent) -> DraftValidation:
        """Report every finding at once (PROMPTS-025)."""
        report = validate_content(content, flag_enabled=self.flag_reader)
        for location, placeholder in find_unsubstituted_refs(content):
            report.errors.append(
                _issue(
                    "PROMPTS-025",
                    f"Unsubstituted template reference {placeholder} at {location}; a "
                    "{{ref:…}} placeholder must be rebound by the import that delivers this "
                    "prompt before it can be published",
                    location,
                )
            )
        report.valid = not report.errors
        return report

    # ------------------------------------------------------------- internals
    def _get_mutable(self, prompt_id: str) -> PromptMetadata:
        meta = self.get_prompt(prompt_id)
        if meta.is_system_owned:
            raise SystemPromptReadOnlyError(prompt_id)
        return meta

    def _build_draft(
        self,
        prompt_id: str,
        content: dict[str, Any],
        *,
        base_version: str | None,
        user_id: str,
    ) -> Draft:
        payload = dict(content)
        payload.update(
            {
                "prompt_id": prompt_id,
                "tenant_id": self.tenant_id,
                "base_version": base_version,
                "updated_at": get_current_timestamp(),
                "updated_by": user_id,
            }
        )
        return Draft.model_validate(payload)

    @staticmethod
    def _content_payload(content: PromptContent) -> dict[str, Any]:
        """The versionable content fields only, stripped of identity and audit."""
        return content.model_dump(mode="json", include=set(PromptContent.model_fields))

    @staticmethod
    def _derived(content: PromptContent) -> Derived:
        needs = derive_needs(content)
        return Derived(
            input_modalities=needs.input_modalities,
            produces=(
                "segments"
                if content.prompt_type == PromptType.SEGMENTATION
                else content.produces.value
            ),
            needs=needs,
        )

    def _compile_content(
        self,
        content: PromptContent,
        values: dict[str, Any],
        *,
        version: str | None,
        draft: bool,
        prompt_id: str | None = None,
    ) -> CompileResult:
        """Render content into IR and assemble the compile result."""
        expanded = content
        if not isinstance(content, Version):
            expanded = self._expand_schema_bindings(content, for_publish=False)

        resolved_schema = self._resolve_output_schema(expanded)
        outcome = render(expanded, values=values, resolved_output_schema=resolved_schema)

        segmentation = None
        if expanded.prompt_type == PromptType.SEGMENTATION:
            segmentation = SegmentationBlock(
                time_source=expanded.time_source,
                segment_duration=expanded.segment_duration,
                definitions=list(expanded.definitions),
            )
        output = None
        if expanded.output is not None or segmentation is not None:
            output = ResolvedOutput(
                resolved_schema=resolved_schema,
                strict=bool(expanded.output.strict) if expanded.output else False,
            )
        return CompileResult(
            prompt_id=getattr(content, "prompt_id", "") if prompt_id is None else prompt_id,
            version=version,
            draft=draft,
            prompt_type=expanded.prompt_type,
            produces=expanded.produces,
            ir=outcome.ir,
            segmentation=segmentation,
            output=output,
            settings=expanded.recommended.settings if expanded.recommended else Settings(),
            recommended_model=expanded.recommended.model if expanded.recommended else None,
            needs=derive_needs(expanded),
            estimated_tokens=outcome.estimated_tokens,
            content_digest=(
                content.content_digest
                if isinstance(content, Version) and content.content_digest
                else content_digest(expanded)
            ),
            warnings=outcome.warnings,
        )

    def _expand_schema_bindings(
        self, content: PromptContent, *, for_publish: bool
    ) -> PromptContent:
        """Build every schema-bound definition's ``fields`` from its block."""
        if content.prompt_type != PromptType.SEGMENTATION:
            return content
        content = apply_video_coverage(content)
        if not any(is_bound(d) for d in content.definitions):
            return content
        if self.schema_gateway is None:
            raise OutputContractError(
                "Schema-bound definitions need the Schema Service, which is not configured"
            )
        expanded = []
        for definition in content.definitions:
            binding = definition.schema_binding
            if binding is None:
                expanded.append(definition)
                continue
            block_id, major, block_fields = self.schema_gateway.resolve_block_fields(
                namespace=binding.namespace,
                major=binding.major,
                # A NEW binding may not take a deprecated major; an explicit pin keeps
                # compiling (SCHEMA-017), exactly as a schemaRef does.
                allow_deprecated=not (for_publish and binding.major is not None),
            )
            expanded.append(
                expand_bound_definition(
                    definition, block_id=block_id, major=major, block_fields=block_fields
                )
            )
        return content.model_copy(update={"definitions": expanded})

    def _resolve_output_schema(self, content: PromptContent) -> dict[str, Any] | None:
        """The JSON Schema the answer must conform to, if any."""
        if content.prompt_type == PromptType.SEGMENTATION:
            if not content.definitions:
                return None
            if is_transcript_contract(content):
                return derive_transcript_json_schema(content.definitions)
            return derive_segment_json_schema(content.definitions)
        if content.output is None:
            return None
        if content.output.schema_ref is not None:
            return self._resolve_schema_ref(content.output.schema_ref)
        return content.output.json_schema

    def _resolve_all_schemas(self, content: PromptContent) -> None:
        """Resolve every pinned schema at publish, failing closed (SCHEMA-017)."""
        if content.output is not None and content.output.schema_ref is not None:
            self._resolve_schema_ref(content.output.schema_ref, allow_deprecated=False)

    def _resolve_schema_ref(
        self, ref: SchemaRef, *, allow_deprecated: bool = True
    ) -> dict[str, Any]:
        if self.schema_gateway is None:
            raise OutputContractError("Schema Service gateway is not configured")
        try:
            return self.schema_gateway.resolve(
                block_id=ref.block_id, major=ref.major, allow_deprecated=allow_deprecated
            )
        except TypeError:
            return self.schema_gateway.resolve(block_id=ref.block_id, major=ref.major)

    def _publish(self, event: Any) -> None:
        """Announce a committed change.

        With the outbox publisher the row is recorded before the bus is tried, so a bus
        failure delays the event rather than losing it; the request itself never
        fails on publish.
        """
        try:
            self.event_publisher(event)
        except Exception as exc:
            logger.warning("Failed to publish event", extra={"error": str(exc)})


def _has_content(draft: Draft) -> bool:
    return bool(draft.body or draft.instructions or draft.variables or draft.definitions)


def _issue(code: str, message: str, field: str | None) -> ValidationIssue:
    return ValidationIssue(code=code, message=message, field=field)


def _bump_between(current: str | None, target: str) -> str:
    if current is None:
        return "major"
    a, b = SemVer.parse(current), SemVer.parse(target)
    if b.major != a.major:
        return "major"
    if b.minor != a.minor:
        return "minor"
    return "patch"


def content_digest(content: PromptContent) -> str:
    """SHA-256 over the version's canonical content (identity and audit excluded)."""
    import hashlib
    import json

    payload = PromptService._content_payload(content)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()

"""Prompt Service v2 business logic — pure orchestration layer.

Coordinates the repository and the Schema/Pipelines gateways (all injected) and
publishes domain events. Pure Python: imports ``domain.*`` and ``shared_utilities``
only — never ``infra`` or ``api`` (adapters/gateways are injected; AGENTS.md B1).

The two paths that matter:

**Publish** freezes the draft into an immutable version. Order is deliberate:
segment/slot/variable shape → structural substitution → derived capabilities →
the binding and cost gates → schema resolution → write. Gates run *after*
substitution because a template variable can change what the prompt requires, and
*before* the write because a version is immutable once written.

**Compile** renders a published version into the provider-agnostic IR. It never
selects a destination, never names a provider field, and never calls a model. It
returns the IR plus everything the Models Service needs to select and gate a
destination on its own: derived capability requirements, modalities, the output
contract with its resolved schema, tool definitions, and ``awaiting_bindings``.

"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from domain.compiler import validate_segment_bodies
from domain.errors import (
    AliasNotFoundError,
    AmbiguousPromptReferenceError,
    CannotDeleteLatestAliasError,
    DeprecatedVersionAliasError,
    InvalidSlugError,
    LimitExceededError,
    OutputContractError,
    PromptArchivedError,
    PromptNotFoundError,
    PromptReferencedError,
    PromptSlugExistsError,
    RestoreWindowExpiredError,
    SystemPromptReadOnlyError,
    TemplateSyntaxError,
    VersionNotFoundError,
)
from domain.events import (
    PromptAliasUpdated,
    PromptArchived,
    PromptCompiled,
    PromptCreated,
    PromptRestored,
    PromptUpdated,
    PromptVersionDeprecated,
    PromptVersionPublished,
)
from domain.models import (
    BindingValidation,
    CompileResult,
    Draft,
    DraftValidation,
    PromptContent,
    PromptMetadata,
    PromptStatus,
    SchemaRef,
    Segment,
    SegmentContentType,
    ValidationIssue,
    Version,
    VersionStatus,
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
from domain.substitution import apply_template_variables
from domain.ulid import new_ulid
from domain.validation import (
    DEFAULT_MAX_PASS_COUNT,
    MAX_ALIASES,
    MAX_PROMPTS_PER_TENANT,
    MAX_VERSIONS_PER_PROMPT,
    apply_binding_gate,
    apply_cost_gate,
    collect_awaiting_bindings,
    derive_capability_requirements,
    find_unsubstituted_refs,
    is_reserved_alias,
    validate_output_contract,
    validate_output_contract_segments,
    validate_segments,
    validate_slots,
    validate_template_variables,
)

from shared_utilities.events import publish_event

logger = Logger(child=True)

_RESTORE_WINDOW_DAYS = 90
_DEFAULT_ALIAS = "latest"

#: Segment content types whose ``media_url`` is a rendered template (see renderer).
_MEDIA_URL_CONTENT_TYPES = frozenset(
    {
        SegmentContentType.IMAGE_REF,
        SegmentContentType.VIDEO_REF,
        SegmentContentType.AUDIO_REF,
        SegmentContentType.FILE_REF,
    }
)


class PromptService:
    """Orchestrates prompt lifecycle, publishing, and IR compilation."""

    def __init__(
        self,
        repository: Any,
        *,
        schema_gateway: Any = None,
        pipelines_gateway: Any = None,
        max_pass_count: int = DEFAULT_MAX_PASS_COUNT,
    ) -> None:
        self.repository = repository
        self.schema_gateway = schema_gateway
        self.pipelines_gateway = pipelines_gateway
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
    ) -> PromptMetadata:
        """Create a prompt with an editable draft (no published version yet).

        ``slug`` is the prompt's stable reference. An **authored** slug is taken
        verbatim and refused if held (PROMPTS-026): the author chose it because
        something will bind it, so silently handing back a different one would
        break that binding at the first compile. A **derived** slug (from ``name``)
        is disambiguated instead — nothing has been told the value yet.
        """
        # Bounded single-partition list is the cheapest count source at this scale.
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

        prompt_id = new_ulid()
        timestamp = get_current_timestamp()
        draft = self._build_draft(
            prompt_id, draft_content or {}, base_version=None, user_id=user_id
        )
        if draft.segments:
            self._validate_shape(draft)

        meta = PromptMetadata(
            prompt_id=prompt_id,
            tenant_id=self.tenant_id,
            name=name,
            slug=slug,
            description=description,
            category=draft.category,
            tags=tags,
            modality_io=draft.modality_io,
            capability_requirements=derive_capability_requirements(draft),
            team_id=team_id,
            # A prompt with no published version is a draft, not an active
            # resource: nothing can resolve it yet.
            status=PromptStatus.DRAFT,
            owner=user_id,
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
                category=draft.category.value,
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

        Read surfaces (``GET /prompts/{ref}``, ``POST /prompts/{ref}/compile``, the
        pipelines binding a node stores) accept either, so a workflow body can say
        ``product-shot-description`` and a picker can store the ULID, and both
        compile the same prompt. Lifecycle writes stay id-addressed.

        Order matters and is deliberate:

        1. **Id first.** A prompt whose id happens to look like a slug — every
           template-seeded prompt, whose ids are deterministic slugs — must keep
           resolving as itself even if another prompt later derives the same slug.
        2. **Slug marker.** The per-tenant ``PROMPTSLUG#`` row.
        3. **Catalog fallback, self-healing.** Prompts created before slugs were
           unique carry a ``slug`` attribute but no marker. A bounded
           single-partition scan finds them; exactly one match claims a marker so
           the next resolution is a key read, and more than one is reported as
           ambiguous (PROMPTS-028) rather than picked arbitrarily.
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
        prompt_id = matches[0]
        # Lost race ⇒ someone else claimed the same slug for a same-slug prompt in
        # the meantime; the marker is now authoritative either way.
        if not self.repository.claim_slug(ref, prompt_id):
            return self.repository.get_prompt_id_by_slug(ref) or prompt_id
        return prompt_id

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
        self,
        prompt_id: str,
        updates: dict[str, Any],
        user_id: str,
    ) -> PromptMetadata:
        """Apply a partial update to catalog metadata only (never content)."""
        meta = self._get_mutable(prompt_id)

        new_name = updates.pop("name", None)
        if new_name is not None and new_name != meta.name:
            self.repository.rename(meta, new_name, user_id)
            # The slug is a reference and freezes at first publish: after that a
            # workflow may bind it, and a rename must not break the binding.
            # Before then nothing can be bound (there is no alias to compile), so
            # the slug follows the name.
            if meta.latest_published_version is None:
                new_slug = self._derive_free_slug(new_name)
                if new_slug != meta.slug:
                    self.repository.reslug(prompt_id, meta.slug, new_slug, user_id)

        if updates:
            self.repository.update_meta(prompt_id, updates, user_id)

        result = self.repository.get_meta(prompt_id)
        if result is None:
            raise PromptNotFoundError(prompt_id)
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
        """The prompt's display-name timeline, oldest first."""
        self.get_prompt(prompt_id)
        return self.repository.list_name_history(prompt_id)

    def duplicate_prompt(self, prompt_id: str, user_id: str, *, new_name: str) -> PromptMetadata:
        """Create a new prompt whose draft copies the source's latest version/draft."""
        source = self.get_prompt(prompt_id)
        content_source: Draft | Version | None
        if source.latest_published_version:
            content_source = self.repository.get_version(prompt_id, source.latest_published_version)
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
            # A prompt always has a draft; defensively return an empty one.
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
        """Replace the draft content, returning the saved draft + validation results.

        Shape errors that make the draft unrepresentable are raised; the softer
        template/slot findings come back in the ``DraftValidation`` so an author
        can save work in progress and see what still needs fixing.
        """
        meta = self._get_mutable(prompt_id)
        existing = self.repository.get_draft(prompt_id)
        base_version = existing.base_version if existing else meta.latest_published_version
        draft = self._build_draft(prompt_id, content, base_version=base_version, user_id=user_id)
        self._validate_shape(draft)

        saved = self.repository.put_draft(prompt_id, draft, expected_updated_at=expected_updated_at)
        # Keep the catalog facets in step with the draft while unpublished, so the
        # editor's filters match what the author is actually building. Once a
        # version exists the facets describe the *published* prompt and must not
        # drift with every draft keystroke.
        if meta.latest_published_version is None:
            self.repository.update_meta(
                prompt_id,
                {
                    "category": saved.category.value,
                    "modality_io": saved.modality_io.model_dump(mode="json"),
                    "capability_requirements": derive_capability_requirements(saved).model_dump(
                        mode="json"
                    ),
                },
                user_id,
            )
        return saved, self.validate_content(saved)

    def validate_draft(self, prompt_id: str) -> DraftValidation:
        return self.validate_content(self.get_draft(prompt_id))

    def compile_draft(
        self,
        prompt_id: str,
        slot_values: dict[str, Any],
        *,
        history: list[dict[str, Any]] | None = None,
    ) -> CompileResult:
        """Preview-compile the current draft (no persistence, no gates).

        Gates are publish-time decisions; blocking a preview on them would stop an
        author from seeing the very output that explains why a gate fires.
        """
        meta = self.get_prompt(prompt_id)
        draft = self.get_draft(prompt_id)
        result = self._compile_content(
            draft,
            slot_values,
            version=0,
            alias=None,
            history=history,
        )
        result.name = meta.name
        result.slug = meta.slug
        return result

    # ------------------------------------------------------------- versions
    def list_versions(self, prompt_id: str) -> list[Version]:
        self.get_prompt(prompt_id)
        return self.repository.list_versions(prompt_id)

    def get_version(self, prompt_id: str, version: int) -> Version:
        self.get_prompt(prompt_id)
        v = self.repository.get_version(prompt_id, version)
        if v is None:
            raise VersionNotFoundError(prompt_id, version)
        return v

    def publish_version(self, prompt_id: str, release_notes: str, user_id: str) -> Version:
        """Freeze the current draft into the next immutable version.

        Runs the full publish pipeline: shape validation, template validation,
        structural substitution, capability derivation, the binding and cost gates, and schema
        resolution. Everything that can be checked is checked here, because after
        this point the version cannot be edited.
        """
        meta = self._get_mutable(prompt_id)
        draft = self.get_draft(prompt_id)

        self._validate_shape(draft)
        result = self.validate_content(draft)
        if not result.valid:
            first = result.errors[0].message if result.errors else "Template syntax error"
            raise TemplateSyntaxError(first)

        # Structural substitution first: a template variable can rewrite a segment
        # body, a schema ref, or the guardrail, all of which change what the gates
        # must judge.
        substituted = apply_template_variables(draft)
        # Schema-bound segment definitions get their fields from the blocks they write,
        # pinned to the major resolved NOW: the version freezes the shape it was published
        # with, exactly as it freezes a substituted body.
        substituted = self._expand_schema_bindings(substituted, for_publish=True)
        capabilities = derive_capability_requirements(substituted)

        # Gates. Only the two this service can judge: bindings and cost. The
        # capability and integration gates need the destination catalog and integration
        # state, which the Models Service owns and applies against the destination it
        # actually selects — a copy here could only ever be a no-op.
        apply_binding_gate(substituted, binding_types={"template_variable"})
        apply_cost_gate(substituted.output_contract, threshold=self.max_pass_count)

        # Resolve every pinned schema now, so publish fails closed rather than
        # producing a version that cannot be compiled.
        self._resolve_all_schemas(substituted)

        next_version = (meta.latest_published_version or 0) + 1
        if next_version > MAX_VERSIONS_PER_PROMPT:
            raise LimitExceededError(f"Prompt version limit of {MAX_VERSIONS_PER_PROMPT} reached")

        timestamp = get_current_timestamp()
        version = Version(
            prompt_id=prompt_id,
            tenant_id=self.tenant_id,
            version=next_version,
            name=meta.name,
            slug=meta.slug,
            status=VersionStatus.PUBLISHED,
            release_notes=release_notes,
            released_at=timestamp,
            published_by=user_id,
            created_at=draft.updated_at or timestamp,
            created_by=user_id,
            # Substituted content is what gets frozen: the version records the
            # shape it was published with, not the parameterized template.
            **self._content_payload(substituted),
        )
        version.capability_requirements = capabilities

        rebased_draft = self._build_draft(
            prompt_id,
            self._content_payload(draft),
            base_version=next_version,
            user_id=user_id,
        )
        published = self.repository.publish_version(meta, version, rebased_draft)
        self._publish(
            PromptVersionPublished(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                version=next_version,
                category=version.category.value,
                input_modalities=[m.value for m in version.modality_io.input],
                output_modalities=[m.value for m in version.modality_io.output],
                capability_requirements=capabilities.model_dump(mode="json"),
                pass_count=version.output_contract.pass_count if version.output_contract else 1,
                published_by=user_id,
                name=meta.name,
                content_digest=content_digest(version),
            )
        )
        return published

    def deprecate_version(
        self, prompt_id: str, version: int, message: str, user_id: str
    ) -> Version:
        self.get_version(prompt_id, version)  # raises VersionNotFoundError
        deprecated = self.repository.deprecate_version(prompt_id, version, message)
        self._publish(
            PromptVersionDeprecated(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                version=version,
                deprecated_by=user_id,
            )
        )
        return deprecated

    # ------------------------------------------------------------- aliases
    def list_aliases(self, prompt_id: str) -> dict[str, int]:
        return self.get_prompt(prompt_id).aliases

    def set_alias(self, prompt_id: str, alias: str, version: int, user_id: str) -> PromptMetadata:
        meta = self._get_mutable(prompt_id)
        if len(meta.aliases) >= MAX_ALIASES and alias not in meta.aliases:
            raise LimitExceededError(f"Prompt alias limit of {MAX_ALIASES} reached")
        target = self.repository.get_version(prompt_id, version)
        if target is None:
            raise VersionNotFoundError(prompt_id, version)
        if target.status == VersionStatus.DEPRECATED:
            raise DeprecatedVersionAliasError(version)
        previous = meta.aliases.get(alias)
        updated = self.repository.set_alias(prompt_id, alias, version, user_id)
        self._publish(
            PromptAliasUpdated(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                alias=alias,
                previous_version=previous,
                new_version=version,
                performed_by=user_id,
            )
        )
        return updated

    def delete_alias(self, prompt_id: str, alias: str, user_id: str) -> PromptMetadata:
        meta = self._get_mutable(prompt_id)
        if is_reserved_alias(alias):
            raise CannotDeleteLatestAliasError()
        if alias not in meta.aliases:
            raise AliasNotFoundError(prompt_id, alias)
        previous = meta.aliases.get(alias)
        updated = self.repository.delete_alias(prompt_id, alias, user_id)
        self._publish(
            PromptAliasUpdated(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                alias=alias,
                previous_version=previous,
                new_version=None,
                performed_by=user_id,
            )
        )
        return updated

    # ------------------------------------------------------------- compile
    def compile(
        self,
        prompt_id: str,
        *,
        alias: str | None,
        version: int | None,
        slot_values: dict[str, Any],
        history: list[dict[str, Any]] | None = None,
        requested_by: str = "",
    ) -> CompileResult:
        """Resolve alias/version fresh and render a published version into IR."""
        meta = self.get_prompt(prompt_id)
        if meta.status == PromptStatus.ARCHIVED:
            raise PromptArchivedError(prompt_id)

        if version is None:
            alias = alias or _DEFAULT_ALIAS
            version = meta.aliases.get(alias)
            if version is None:
                raise AliasNotFoundError(prompt_id, alias)
        resolved = self.repository.get_version(prompt_id, version)
        if resolved is None:
            raise VersionNotFoundError(prompt_id, version)

        result = self._compile_content(
            resolved,
            slot_values,
            version=version,
            alias=alias,
            history=history,
        )
        result.name = meta.name
        result.slug = meta.slug
        self._publish(
            PromptCompiled(
                prompt_id=prompt_id,
                tenant_id=self.tenant_id,
                version=version,
                alias=alias,
                estimated_tokens=result.ir.estimated_tokens,
                redacted_slot_count=len(result.redacted_slots),
                requested_by=requested_by,
            )
        )
        return result

    # ------------------------------------------------------------- bindings
    def validate_bindings(
        self,
        prompt_id: str,
        *,
        alias: str | None,
        version: int | None,
        slot_names: list[str],
    ) -> BindingValidation:
        """Check a consumer's slot NAMES against the prompt's declaration.

        No render, no gates, no slot values: this answers "can this node bind this
        prompt?" at pipeline authoring time, when the values are still
        ``{{nodes.x.output.y}}`` expressions. Resolution order is the compile order
        (explicit version, then alias, defaulting to ``latest``) — and when the
        prompt has NO published version yet the draft is used and reported as such,
        because a prompt still being authored is still bindable, and an import that
        creates the pipeline before it publishes the prompt must not be refused.
        """
        meta = self.get_prompt(prompt_id)
        if meta.status == PromptStatus.ARCHIVED:
            raise PromptArchivedError(prompt_id)

        content: PromptContent
        resolved_version: int | None = None
        resolved_against = "version"
        if version is not None:
            found = self.repository.get_version(prompt_id, version)
            if found is None:
                raise VersionNotFoundError(prompt_id, version)
            content, resolved_version = found, version
        elif meta.latest_published_version is not None:
            alias = alias or _DEFAULT_ALIAS
            pinned = meta.aliases.get(alias)
            if pinned is None:
                raise AliasNotFoundError(prompt_id, alias)
            found = self.repository.get_version(prompt_id, pinned)
            if found is None:
                raise VersionNotFoundError(prompt_id, pinned)
            content, resolved_version = found, pinned
        else:
            content = self.get_draft(prompt_id)
            resolved_against = "draft"

        declared = {slot.name for slot in content.slots}
        supplied = set(slot_names)
        required = {slot.name for slot in content.slots if slot.required and slot.default is None}
        return BindingValidation(
            prompt_id=prompt_id,
            slug=meta.slug,
            version=resolved_version,
            alias=alias if resolved_against == "version" and version is None else None,
            resolved_against=resolved_against,
            slots=list(content.slots),
            unknown_slots=sorted(supplied - declared),
            missing_required_slots=sorted(required - supplied),
            modality_io=content.modality_io,
            capability_requirements=derive_capability_requirements(content),
            output_contract=content.output_contract,
        )

    # ------------------------------------------------------------- archive
    def archive_prompt(self, prompt_id: str, user_id: str) -> PromptMetadata:
        """Archive (soft-delete) the prompt unless active pipelines reference it."""
        meta = self._get_mutable(prompt_id)
        if meta.status == PromptStatus.ARCHIVED:
            return meta

        if self.pipelines_gateway is not None:
            # Raises CircuitBreakerOpenError (SERVICE_UNAVAILABLE) when unreachable
            # → caller fails archive closed (never archives blind). A pipeline may
            # bind this prompt by id OR by slug, so both references are asked
            # about; missing the slug would let an archive through while a live
            # pipeline still compiles it.
            refs = [prompt_id] + ([meta.slug] if meta.slug and meta.slug != prompt_id else [])
            referencing: list[str] = []
            for ref in refs:
                for pipeline in self.pipelines_gateway.references_prompt(self.tenant_id, ref):
                    if pipeline and pipeline not in referencing:
                        referencing.append(pipeline)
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
        if meta.status != PromptStatus.ARCHIVED:
            return meta
        if meta.scheduled_purge_at:
            try:
                purge = datetime.fromisoformat(meta.scheduled_purge_at.replace("Z", "+00:00"))
                if datetime.now(UTC) > purge:
                    raise RestoreWindowExpiredError(prompt_id)
            except ValueError:
                pass

        # Restore to the status the prompt actually warrants: a prompt that never
        # published is still a draft, not active.
        restored_status = (
            PromptStatus.ACTIVE if meta.latest_published_version else PromptStatus.DRAFT
        )
        updated = self.repository.update_meta(
            prompt_id,
            {
                "status": restored_status.value,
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
        """Validate segment bodies against declared slots.

        Reports rather than raises: an author editing a prompt needs to see every
        problem at once, not just the first one.
        """
        bodies = {
            seg.segment_id or f"segment@{seg.order}": seg.template_body
            for seg in content.ordered_segments()
            # Only text-bearing content types run through the template compiler.
            if seg.content_type
            not in (SegmentContentType.JSON_SCHEMA, SegmentContentType.ENTITY_REF)
        }
        # ``media_url`` is rendered exactly like a body (see renderer), so it is
        # validated exactly like one: an undeclared slot there is the same
        # authoring fault as one in the text, and reporting it under the same
        # label keeps the author looking at one segment.
        for seg in content.ordered_segments():
            if seg.media_url and seg.content_type in _MEDIA_URL_CONTENT_TYPES:
                bodies[f"{seg.segment_id or f'segment@{seg.order}'}.mediaUrl"] = seg.media_url
        slot_names = {slot.name for slot in content.slots}
        compiled = validate_segment_bodies(bodies, slot_names)

        errors = [
            ValidationIssue(
                code="PROMPTS-006",
                message=e.message,
                segment_id=e.segment_id,
                line=e.line or None,
                column=e.column or None,
            )
            for e in compiled.errors
        ]
        warnings = [
            ValidationIssue(
                code="PROMPTS-006",
                message=w.message,
                segment_id=w.segment_id,
                line=w.line or None,
                column=w.column or None,
            )
            for w in compiled.warnings
        ]

        # A ``{{ref:…}}`` is the Templates Service's cross-resource placeholder,
        # rebound at import to the id the sibling resource received in this
        # tenant. It has no meaning to the compiler: in a body it is an undeclared
        # slot named ``ref:x`` (already an error above), but in ``schemaRef.blockId``
        # or a media URL it would be stored and rendered as a literal. One left
        # behind means the import did not substitute it — the pipeline that binds
        # this prompt would then compile against a schema id that does not exist
        # or send the string ``{{ref:…}}`` to a model as an image URL.
        for location, placeholder in find_unsubstituted_refs(content):
            errors.append(
                ValidationIssue(
                    code="PROMPTS-025",
                    message=(
                        f"Unsubstituted template reference {placeholder} at {location}; "
                        "a {{ref:…}} placeholder must be rebound by the import that "
                        "delivers this prompt before it can be published"
                    ),
                    field=location,
                )
            )

        # Unresolved bindings are a warning on a draft and a gate at publish, so
        # the author sees them coming.
        for binding in collect_awaiting_bindings(content):
            warnings.append(
                ValidationIssue(
                    code="PROMPTS-021",
                    message=str(binding.get("description", "Unresolved binding")),
                    field=str(binding.get("placeholder", "")),
                )
            )

        return DraftValidation(
            valid=compiled.valid and not errors, errors=errors, warnings=warnings
        )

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
        base_version: int | None,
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
    def _validate_shape(content: PromptContent) -> None:
        """Structural validation that must hold for the content to be storable."""
        validate_segments(content.segments)
        validate_slots(content.slots)
        validate_template_variables(content.template_variables, content.slots)
        validate_output_contract(content.output_contract)
        validate_output_contract_segments(content)

    def _compile_content(
        self,
        content: PromptContent,
        slot_values: dict[str, Any],
        *,
        version: int,
        alias: str | None,
        history: list[dict[str, Any]] | None,
    ) -> CompileResult:
        """Render content into IR and assemble the compile result."""
        # A draft may still carry unbound template variables; a published version
        # was substituted at publish, so this is a no-op there.
        substituted = apply_template_variables(content)
        # Likewise schema bindings: a version froze its expanded fields at publish, a draft
        # is expanded fresh so a preview shows what publish would freeze.
        if not isinstance(content, Version):
            substituted = self._expand_schema_bindings(substituted, for_publish=False)

        resolved_schemas = self._resolve_segment_schemas(substituted.segments)
        # An ``output_contract`` segment renders the contract's schema into the
        # prompt; when that contract is a schema_ref, the renderer needs it resolved
        # under the same key the schema_ref path uses.
        contract = substituted.output_contract
        if (
            contract is not None
            and contract.schema_ref is not None
            and any(
                seg.content_type == SegmentContentType.OUTPUT_CONTRACT
                for seg in substituted.segments
            )
        ):
            key = f"{contract.schema_ref.block_id}/{contract.schema_ref.major}"
            resolved_schemas.setdefault(key, self._resolve_schema_ref(contract.schema_ref))
        outcome = render(
            substituted,
            slot_values=slot_values,
            history=history,
            resolved_schemas=resolved_schemas,
        )

        return CompileResult(
            prompt_id=getattr(content, "prompt_id", ""),
            version=version,
            alias=alias,
            category=substituted.category,
            modality_io=substituted.modality_io,
            capability_requirements=derive_capability_requirements(substituted),
            ir=outcome.ir,
            tool_definitions=self._tool_definitions(substituted),
            output_contract=substituted.output_contract,
            resolved_output_schema=self._resolve_output_schema(substituted),
            awaiting_bindings=collect_awaiting_bindings(substituted),
            invocation_context=substituted.invocation_context,
            redacted_slots=outcome.redacted_slots,
        )

    def _expand_schema_bindings(
        self, content: PromptContent, *, for_publish: bool
    ) -> PromptContent:
        """Build every schema-bound segment definition's ``fields`` from its block.

        Fails closed (``OutputContractError``) when a block cannot be resolved, and with
        ``SegmentDefinitionError`` naming every guidance problem. When the contract carries
        no schema of its own, the documentary ``jsonSchema`` is derived from the result.
        """
        contract = content.output_contract
        if contract is None:
            return content
        covered = apply_video_coverage(contract)
        if covered is not contract:
            contract = covered
            content = content.model_copy(update={"output_contract": contract})
        if not any(is_bound(d) for d in contract.segment_definitions):
            if is_transcript_contract(contract):
                return content.model_copy(
                    update={
                        "output_contract": contract.model_copy(
                            update={
                                "json_schema": derive_transcript_json_schema(
                                    contract.segment_definitions
                                )
                            }
                        )
                    }
                )
            return content
        if self.schema_gateway is None:
            raise OutputContractError(
                "Schema-bound segment definitions need the Schema Service, which is not configured"
            )
        expanded = []
        for definition in contract.segment_definitions:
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
        update: dict[str, Any] = {"segment_definitions": expanded}
        if is_transcript_contract(contract):
            # Always regenerated: the answer schema follows the definitions, never a copy.
            update["json_schema"] = derive_transcript_json_schema(expanded)
        elif contract.schema_ref is None and not contract.json_schema:
            update["json_schema"] = derive_segment_json_schema(expanded)
        return content.model_copy(update={"output_contract": contract.model_copy(update=update)})

    def _tool_definitions(self, content: PromptContent) -> list[dict[str, Any]]:
        """Resolve tool bindings into provider-agnostic tool definitions.

        Name + description + input schema, and nothing else. Each destination's
        tool wire format differs; converting to it is the Models Service's job.
        """
        definitions: list[dict[str, Any]] = []
        for tool in content.invocation_context.tool_bindings:
            schema = tool.input_schema
            if schema is None and tool.schema_ref is not None:
                schema = self._resolve_schema_ref(tool.schema_ref)
            definitions.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": schema or {"type": "object", "properties": {}},
                }
            )
        return definitions

    def _resolve_segment_schemas(self, segments: list[Segment]) -> dict[str, dict[str, Any]]:
        """Resolve every ``schema_ref`` segment, keyed for the renderer."""
        resolved: dict[str, dict[str, Any]] = {}
        for seg in segments:
            if seg.content_type != SegmentContentType.SCHEMA_REF or seg.schema_ref is None:
                continue
            ref = seg.schema_ref
            key = f"{ref.block_id}/{ref.major}"
            if key not in resolved:
                resolved[key] = self._resolve_schema_ref(ref)
        return resolved

    def _resolve_output_schema(self, content: PromptContent) -> dict[str, Any] | None:
        """The compiled JSON Schema the response must conform to, if any."""
        contract = content.output_contract
        if contract is None:
            return None
        if contract.schema_ref is not None:
            return self._resolve_schema_ref(contract.schema_ref)
        return contract.json_schema

    def _resolve_all_schemas(self, content: PromptContent) -> None:
        """Resolve every schema the content pins, failing closed at publish.

        Publish is the *new binding* moment, so SCHEMA-017's reject-new rule
        applies: a deprecated schema may keep serving already-published
        prompts, but a fresh version may not pin it.
        """
        for seg in content.segments:
            if seg.content_type == SegmentContentType.SCHEMA_REF and seg.schema_ref is not None:
                self._resolve_schema_ref(seg.schema_ref, allow_deprecated=False)
        contract = content.output_contract
        if contract is not None and contract.schema_ref is not None:
            self._resolve_schema_ref(contract.schema_ref, allow_deprecated=False)
        for tool in content.invocation_context.tool_bindings:
            if tool.input_schema is None and tool.schema_ref is not None:
                self._resolve_schema_ref(tool.schema_ref, allow_deprecated=False)

    def _resolve_schema_ref(
        self, ref: SchemaRef, *, allow_deprecated: bool = True
    ) -> dict[str, Any]:
        if self.schema_gateway is None:
            raise OutputContractError("Schema Service gateway is not configured")
        try:
            return self.schema_gateway.resolve(
                block_id=ref.block_id,
                major=ref.major,
                allow_deprecated=allow_deprecated,
            )
        except TypeError:
            # Gateway/test fakes without the SCHEMA-017 switch.
            return self.schema_gateway.resolve(block_id=ref.block_id, major=ref.major)

    def _publish(self, event: Any) -> None:
        try:
            publish_event(event)
        except Exception as exc:  # fire-and-forget — never fail the request on publish
            logger.warning("Failed to publish event", extra={"error": str(exc)})


def content_digest(content: PromptContent) -> str:
    """``content_digest``: SHA-256 over the version's canonical content.

    The versionable content fields only (``_content_payload``), as sorted,
    compact JSON, so identity, names and audit times never change it.
    """
    import hashlib
    import json

    payload = PromptService._content_payload(content)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()

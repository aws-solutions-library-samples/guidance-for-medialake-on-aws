/**
 * `MetadataCard` — the ONE frame both metadata sections render through.
 *
 * `MetadataTableSection` and `FieldGroupSection` differ only in *which fields* they
 * hand this component (see `metadataSectionModel.ts` for the whole distinction).
 * Everything a reader trusts about governed metadata is here, so the two cannot
 * drift apart: the namespace title and machine id, the live/candidate/write-mode
 * chips, the field grid, the candidate banner, the read-only states, and both pills.
 * Who wrote a version is not stated on the card: see the Provenance & activity panel.
 *
 * ## Versioning affordances are not removable by configuration
 *
 * There is no prop, binding or style that turns the version chrome off. A card
 * bound to a governed namespace renders it; a card with no namespace has no version
 * chain to render, which is honest absence. That is the whole enforcement — the
 * definition has no channel to ask for flat values.
 *
 * ## The frame renders before `entity` lands
 *
 * `ViewComponentProps.entity` is OPTIONAL and races view resolution. The namespace
 * and the field list are AUTHORED, so the title, the chips and the field rows come
 * from the definition and fill in as values arrive. A card that waited on `entity`
 * would make the page-open parallelism pointless.
 *
 * ## The editability claim, stated precisely
 *
 * Editability comes exclusively from the Capabilities Contract (`?effective=true`)
 * — nothing here derives a permission. For most *namespace* fields that resolves to
 * the per-namespace **grant** (`metadataNamespaces[ns].write`), because the
 * document carries no per-field editability for un-enumerated namespace fields. The
 * grant IS the contract, so the claim holds; it is said in those words rather than
 * implying a per-field truth that does not exist. The one exception is a field the
 * type enumerates in `keys`, which contributes its own `editable` flag — and whose
 * `editable: false` is the `system-locked` read-only state.
 *
 * ## The failed versions read takes the whole card
 *
 * `SectionErrorState` replaces the content rather than degrading to values-only,
 * and that is a deliberate reading of the versioning rule: rendering the mirror's fields with no
 * version chrome is exactly the "namespace metadata as flat values" the requirement
 * forbids. So a namespace whose version chain cannot be read is a failed section
 * with a retry, not a silently-downgraded one.
 */

import { isEntityWritable } from '../../model/activityModel';
import { useId, useState } from 'react';
import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { Archive, Lock, TriangleAlert } from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { useEffectiveEditability } from '@/shared/api/capabilities';
import { Button, toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
// See `useNamespaceFieldWriter` for why `metadata-edit-model.ts` stays where it is.
import {
  forbiddenMessage,
  isForbidden,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-edit-model';
import {
  useEntityNamespaceVersions,
  useMetadataNamespace,
  usePromoteEntityMetadataVersion,
  type ContextSummary,
} from '../../api';
import type { Entity } from '../../types';
import { isRailPlacement } from '../layout';
import { SectionErrorState } from '../ViewSection';
import { useReportSectionEmpty, useSectionFlags } from '../SectionVisibilityContext';
import { useViewSurface } from '../ViewSurfaceContext';
import type { ViewSectionDefinition } from '../types';
import { EditableField } from './EditableField';
import {
  activeVersionOf,
  candidateVersionOf,
  isFieldEditAffordanceOffered,
  isGateHeldCandidate,
  isInlineEditingEnabled,
  versionCountOf,
  withoutEmptyEntries,
  type MetadataFieldEntry,
} from './metadataSectionModel';
import { useNamespaceFieldWriter } from './useNamespaceFieldWriter';

const NO_ENTRIES: readonly MetadataFieldEntry[] = [];

/** the design system's write mode that explains why a save can land as a candidate. */
const REVIEW_WRITE_MODE = 'review';

/**
 * One icon per read-only state, so no two of them read the same.
 *
 * `Archive` rather than a second warning triangle: `AlertTriangle` is an ALIAS of
 * `TriangleAlert` in lucide-react, so a gate-held card and a deprecated-schema card
 * would have rendered the identical glyph — two states that read the same are not
 * distinguishable, whatever their text says.
 */
const STATE_ICON = { lock: Lock, gate: TriangleAlert, deprecated: Archive } as const;

/** One read-only reason: a stable kind, a distinguishing icon, and visible text. */
interface ReadOnlyState {
  kind: 'grantless' | 'gate-held' | 'deprecated-type';
  icon: keyof typeof STATE_ICON;
  text: string;
}

/**
 * The shared pill surface (DESIGN → pill standard / Surfaces): the `raised` tier,
 * flat rather than glass-on-glass, overlapping the card edge by −10px. The two
 * pills differ only in which corner they take, so the rest is stated once.
 *
 * "The card edge" is the BORDER the reader sees, which `ViewSection` draws, not
 * this component's own root. The root is therefore deliberately not a positioning
 * context: a `relative` here anchored the pills to the content box, one section
 * padding (16px) inside the border, so they floated over the provenance lines
 * instead of sitting half on and half off the edge as they do on asset detail's
 * `NamespaceCard`. `ViewSection` is the `relative` ancestor.
 */
const PILL_CLASS = clsx(
  'absolute -bottom-2.5 rounded-full border px-2 py-0.5 text-micro-1 font-extrabold',
  'border-[var(--surface-raised-border)] bg-[var(--surface-raised-bg)] text-text',
  'transition-colors hover:text-primary'
);

interface MetadataCardProps {
  section: ViewSectionDefinition;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  /** The governed namespace, or `null` for a loose (ungoverned) field group. */
  namespace: string | null;
  /** Field rows in render order — the caller decided which and in what order. */
  entries: readonly MetadataFieldEntry[];
  /**
   * Rows behind the `＋N more fields` pill (the block folds them). Absent for a curated
   * group, which renders exactly what its author listed.
   */
  moreEntries?: readonly MetadataFieldEntry[];
  /**
   * Whether a schema block claims `namespace`, so its config (title, write mode) can
   * be read. `false` for an entity type's own namespace that no block claims
   * (`entity.person`): reading its config is a certain 404, a console error on every
   * person page. Its title is then the namespace id.
   */
  namespaceHasBlock?: boolean;
}

export function MetadataCard({
  section,
  entityId,
  entity,
  summary,
  namespace,
  entries,
  moreEntries = NO_ENTRIES,
  namespaceHasBlock = true,
}: MetadataCardProps) {
  const { t } = useI18n('entities');
  const [showAll, setShowAll] = useState(false);
  const surface = useViewSurface();
  // For `aria-describedby` on the write-mode chip — a hover `title` alone is
  // unreachable without a pointer (review).
  const writeModeHintId = useId();

  // Both reads are `enabled`-gated on a non-empty namespace, so a loose field
  // group issues neither and its `isError` can never be true.
  const namespaceRecord = useMetadataNamespace(namespaceHasBlock ? (namespace ?? '') : '');
  const versionsQuery = useEntityNamespaceVersions(entityId, namespace ?? '');
  const versions = versionsQuery.data;

  const { canWriteNamespace, canPromoteNamespace, isFieldEditable, document } =
    useEffectiveEditability();
  const { can } = usePermission();

  const writer = useNamespaceFieldWriter({ entityId, origin: `section:${section.id}` });
  const promote = usePromoteEntityMetadataVersion(entityId);

  /**
   * The resolvable-type token this entity's capabilities are keyed by.
   *
   * Either page-open read teaches it and neither is a dependency of the other
   * An unknown token is a `keys` MISS in the capabilities document, which
   * is the un-enumerated branch — deny-by-default is unaffected.
   */
  const typeToken = entity?.entityTypeId || summary?.entityType || '';
  const typeEntry = document?.resolvableTypes?.[typeToken];

  const activeVersion = activeVersionOf(versions);
  const candidateVersion = candidateVersionOf(versions);
  const versionCount = versionCountOf(versions);
  const gateHeld = isGateHeldCandidate(versions);
  const writeMode = namespaceRecord.data?.promotionPolicy?.writeMode;
  const title = namespaceRecord.data?.displayName?.trim() || namespace;

  // --- The two-key gate -------------------------------------------
  // Key 1: the AUTHOR toggle, read as `=== true` (the annotation trap).
  // A Trash entry, a purging entity or a merged one is read-only.
  const authorEnabled = isInlineEditingEnabled(section) && isEntityWritable(entity);
  // Key 2: the CALLER's effective capability. A loose field group has no
  // namespace, so the contract carries no grant for it and it is read-only —
  // deny-by-default doing its job, not a missing feature.
  const namespaceWritable = namespace !== null && canWriteNamespace(namespace);
  // Key 3, and it is not a key so much as a precondition: with the type token still
  // unknown, `isFieldEditable` cannot consult `keys[field]` and silently collapses
  // to the grant alone — offering a ✎ over a value whose own `editable` flag has
  // not been read. The whole gate is `isFieldEditAffordanceOffered`, so it is
  // table-testable and the precondition cannot be dropped at one call site.
  const canEditField = (field: string) =>
    isFieldEditAffordanceOffered({
      authorEnabled,
      namespace,
      typeToken,
      field,
      isFieldEditable,
    });
  const isSystemLocked = (field: string) => typeEntry?.keys?.[field]?.editable === false;
  /**
   * Whose schema locked the field — the ENTITY TYPE's, never the namespace's.
   *
   * `keys` is the type's own resolved schema keyed by bare field name, so the
   * verdict is namespace-blind: two governed namespaces sharing a field name share
   * one lock. That fails SAFE (over-restrictive) and is kept, but the explanation
   * must not imply the governed namespace's schema said it — so the type is named
   * and the wording cannot point at the wrong schema (review).
   */
  const lockedBySchema = typeEntry?.displayName?.trim() || typeToken;

  // Empty fields are dropped first, so "+N more" counts fields that have something to
  // show. A field the reader can edit inline stays, empty or not.
  const { hideEmptyFields } = useSectionFlags(section);
  const shown = withoutEmptyEntries(entries, hideEmptyFields, canEditField);
  const behindPill = withoutEmptyEntries(moreEntries, hideEmptyFields, canEditField);
  // The block's display settings decided which rows sit behind the pill; there is no cap.
  const visible = showAll ? [...shown, ...behindPill] : shown;
  const hiddenCount = showAll ? 0 : behindPill.length;
  // The section has nothing to show once no field is left to draw, on the card or behind
  // the pill. Held back until the entity has loaded (an absent entity yields no entries)
  // and while the chain read fails.
  useReportSectionEmpty(
    section,
    entity !== undefined && !versionsQuery.isError && shown.length === 0 && behindPill.length === 0
  );

  // DESIGN gives the `.line` key column two widths: 108px in the rail arrangement,
  // 96px in a zone card. The section's own placement is the only thing that knows
  // which, so it is read here rather than hardcoded to one of the two.
  const keyColumnClass = isRailPlacement(section.placement)
    ? 'grid-cols-[108px_minmax(0,1fr)]'
    : 'grid-cols-[96px_minmax(0,1fr)]';

  /**
   * Save one field, and turn every state change the server reports into a
   * SPECIFIC message plus a refreshed affordance.
   *
   * The branch algebra — which of the three shapes came back, and the capabilities
   * invalidation the 403 needs — lives in {@link useNamespaceFieldWriter}, shared
   * with the key-art picker so neither surface can handle two of three. What is
   * here is the card's own WORDING, and the one thing only the card knows: an
   * `error` string keeps the editor open beside the value it rejects.
   */
  const saveField = async (field: string, next: string): Promise<{ error: string | null }> => {
    if (namespace === null) return { error: t('VIEW_RENDERER.METADATA_SAVE_FAILED') };
    const outcome = await writer.write({
      namespace,
      field,
      value: next,
      forbiddenFallback: t('VIEW_RENDERER.METADATA_FORBIDDEN'),
    });
    switch (outcome.status) {
      case 'saved':
        toast.success(t('VIEW_RENDERER.METADATA_SAVED_TOAST'));
        return { error: null };
      case 'candidate':
        // A gate engaged between render and submit — a state change, not an error.
        toast.success(t('VIEW_RENDERER.METADATA_SAVED_CANDIDATE_TOAST'));
        return { error: null };
      case 'invalid':
        // 422: the editor stays open, so the message sits beside the value.
        return { error: outcome.message };
      case 'forbidden':
        toast.error(outcome.message);
        return { error: outcome.message };
      default: {
        const message = t('VIEW_RENDERER.METADATA_SAVE_FAILED');
        toast.error(message);
        return { error: message };
      }
    }
  };

  const promoteCandidate = () => {
    if (namespace === null || candidateVersion === null) return;
    promote.mutate(
      { namespace, version: candidateVersion },
      {
        onSuccess: (data) => {
          toast.success(t('VIEW_RENDERER.METADATA_PROMOTED_TOAST', { version: data.version }));
        },
        onError: (error) => {
          logger.error('[EntityView] metadata promote failed', { entityId, namespace });
          // `DistinctPromoterRequired` (four-eyes) is a 403 carrying its own
          // message. It cannot be pre-disabled — `requireDistinctPromoter` is
          // resolved from the namespace CONFIG server-side and is not on
          // `MetadataNamespaceRecord` — so it is surfaced verbatim after the fact.
          toast.error(
            isForbidden(error)
              ? forbiddenMessage(error, t('VIEW_RENDERER.METADATA_PROMOTE_FAILED'))
              : t('VIEW_RENDERER.METADATA_PROMOTE_FAILED')
          );
        },
      }
    );
  };

  // A governed namespace whose version chain cannot be read is a FAILED section,
  // not a values-only one — see the module doc.
  if (versionsQuery.isError) {
    return <SectionErrorState onRetry={() => void versionsQuery.refetch()} />;
  }

  const readOnlyStates: ReadOnlyState[] = [];
  // Gated on the AUTHOR toggle as well as the grant (review). A card the
  // author never made editable is not read-only *because* of a missing grant, and
  // saying so would ask the reader to request a grant that would restore nothing —
  // on nearly every governed card, since `inlineEditing`'s `default: false` is an
  // unapplied annotation and an omitted flag is the normal shape until the builder's
  // builder starts writing it. The writable half of this reasoning was already
  // right (`metadataSections.test.tsx`: "the namespace IS writable, the author just
  // did not turn editing on"); this is the un-writable half matching it.
  if (authorEnabled && namespace !== null && !namespaceWritable) {
    readOnlyStates.push({
      kind: 'grantless',
      icon: 'lock',
      // Deny-by-default is only usable if the reader learns WHICH grant is
      // missing, so the exact grant string is in the visible text.
      text: t('VIEW_RENDERER.METADATA_READ_ONLY_GRANT', {
        namespace: title ?? namespace,
        grant: `metadata_grants: write · ${namespace}`,
      }),
    });
  }
  if (gateHeld) {
    readOnlyStates.push({
      kind: 'gate-held',
      icon: 'gate',
      text:
        writeMode === REVIEW_WRITE_MODE
          ? t('VIEW_RENDERER.METADATA_GATE_HELD_REVIEW', { version: candidateVersion })
          : t('VIEW_RENDERER.METADATA_GATE_HELD', { version: candidateVersion }),
    });
  }
  if (typeEntry?.deprecated === true) {
    readOnlyStates.push({
      kind: 'deprecated-type',
      icon: 'deprecated',
      // TYPE-level, and worded as such. `MetadataNamespaceRecord` has no
      // deprecation flag and `CapabilityKey` has no `deprecated`, so a
      // per-namespace deprecated state cannot be told honestly and is not faked.
      text: t('VIEW_RENDERER.METADATA_TYPE_DEPRECATED', {
        type: typeEntry.displayName?.trim() || typeToken,
      }),
    });
  }

  return (
    <div data-testid={`metadata-card-${section.id}`} data-namespace={namespace ?? ''}>
      {namespace !== null ? (
        // DESIGN → `mcard .h`: 10px/800 uppercase, tracking .1em, secondary text.
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="truncate text-micro-1 font-extrabold uppercase tracking-[0.1em] text-text-secondary">
            {title}
          </span>
          {/* The machine id stays visible beside the display name — it is what the
              API, the pipelines and the grant strings are keyed by. */}
          {title !== namespace ? (
            <span
              className="truncate font-mono text-micro-1 text-ev-micro-muted"
              data-testid={`metadata-namespace-id-${section.id}`}
            >
              {namespace}
            </span>
          ) : null}
          {activeVersion !== null ? (
            <span
              data-testid={`metadata-active-chip-${section.id}`}
              className="inline-flex items-center rounded-full bg-status-success-bg px-1.5 py-0.5 text-micro-1 font-bold text-status-success-text"
            >
              {t('VIEW_RENDERER.METADATA_ACTIVE_CHIP', { version: activeVersion })}
            </span>
          ) : null}
          {candidateVersion !== null ? (
            <span
              data-testid={`metadata-candidate-chip-${section.id}`}
              className="inline-flex items-center rounded-full bg-status-warning-bg px-1.5 py-0.5 text-micro-1 font-bold text-status-warning-text"
            >
              {t('VIEW_RENDERER.METADATA_CANDIDATE_CHIP', { version: candidateVersion })}
            </span>
          ) : null}
          {writeMode === REVIEW_WRITE_MODE ? (
            <>
              <span
                data-testid={`metadata-write-mode-${section.id}`}
                title={t('VIEW_RENDERER.METADATA_WRITE_MODE_REVIEW_HINT')}
                aria-describedby={writeModeHintId}
                className="inline-flex items-center rounded-full bg-status-warning-bg px-1.5 py-0.5 text-micro-2 font-bold uppercase text-status-warning-text"
              >
                {t('VIEW_RENDERER.METADATA_WRITE_MODE_REVIEW')}
              </span>
              {/* The `title` is for a pointer; this is the same explanation on a
                  non-hover path, which is the pattern `KeyArt` already refuses to
                  do without (review). `sr-only` rather than visible text:
                  the chip is a 9px badge in a wrapping header row and the sentence
                  belongs to it, not beside it. */}
              <span
                id={writeModeHintId}
                data-testid={`metadata-write-mode-hint-${section.id}`}
                className="sr-only"
              >
                {t('VIEW_RENDERER.METADATA_WRITE_MODE_REVIEW_HINT')}
              </span>
            </>
          ) : null}
        </div>
      ) : null}

      {/* The read-only states, each with an ICON and TEXT — never colour alone,
          and never a bare disabled input (EXPERIENCE → four read-only states). */}
      {readOnlyStates.length > 0 ? (
        <ul className="mt-1.5 space-y-1" data-testid={`metadata-read-only-states-${section.id}`}>
          {readOnlyStates.map((state) => {
            const Icon = STATE_ICON[state.icon];
            return (
              <li
                key={state.kind}
                data-testid={`metadata-read-only-${state.kind}-${section.id}`}
                className="flex items-start gap-1 text-micro-1 text-ev-micro-muted"
              >
                <Icon aria-hidden="true" className="mt-[1px] size-3 shrink-0" />
                <span>{state.text}</span>
                {state.kind === 'grantless' && can('update', 'Permission') ? (
                  // Grants are only actionable if you can reach them.
                  <Link
                    to="/settings/permissions"
                    data-testid={`metadata-manage-grants-${section.id}`}
                    className="rounded text-primary underline-offset-2 hover:underline"
                  >
                    {t('VIEW_RENDERER.METADATA_MANAGE_GRANTS')}
                  </Link>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}

      {visible.length === 0 ? (
        <p
          className="mt-2 text-[11px] text-text-secondary"
          data-testid={`metadata-empty-${section.id}`}
        >
          {t('VIEW_RENDERER.METADATA_NO_VALUES')}
        </p>
      ) : (
        // the design system's `.line` rows: a stack of key/value rows on a fixed key column,
        // hairline-separated. One row per field, never a multi-column grid of
        // rows — the point of the key rail is that values line up down the card.
        <dl className="mt-2">
          {visible.map(([field, value], index) => (
            <EditableField
              key={field}
              sectionId={section.id}
              fieldKey={field}
              value={value}
              keyColumnClass={keyColumnClass}
              withHairline={index > 0}
              canEdit={canEditField(field)}
              systemLocked={isSystemLocked(field)}
              systemLockedBy={lockedBySchema}
              onSave={(next) => saveField(field, next)}
            />
          ))}
        </dl>
      )}

      {/* The candidate banner never replaces the live value above it. */}
      {gateHeld ? (
        <div
          data-testid={`metadata-candidate-banner-${section.id}`}
          className="mt-2 flex items-center gap-2 rounded-lg bg-status-warning-bg px-2.5 py-1.5 text-[11px] font-semibold text-status-warning-text"
        >
          <TriangleAlert aria-hidden="true" className="size-3 shrink-0" />
          <span className="min-w-0">
            {t('VIEW_RENDERER.METADATA_CANDIDATE_BANNER', { version: candidateVersion })}
          </span>
          {/* Promote is its OWN grant — a reader who can see the hold but not clear
              it gets the explanation and the history route, not a dead button. */}
          {namespace !== null && canPromoteNamespace(namespace) ? (
            <Button
              variant="ghost"
              size="sm"
              isDisabled={promote.isPending}
              onPress={promoteCandidate}
              data-testid={`metadata-review-${section.id}`}
              className="ml-auto h-6 min-w-0 px-2 text-micro-1"
            >
              {t('VIEW_RENDERER.METADATA_REVIEW')}
            </Button>
          ) : null}
        </div>
      ) : null}

      {/* Provenance — ✦ marks model authorship. `modelId` and `confidence` are on
          the VERSION and nowhere else, which is why this waits on that read. */}
      {/*
        No provenance line and no prompt line. Who wrote this version, with which
        model and prompt, is stated in the Provenance & activity panel (its Metadata
        block reads this same version) and per version in the history the versions
        pill opens. Here the two lines were truncated in a rail card and sat under
        the pill.
      */}
      {/* The pill standard: `morepill` bottom-LEFT … */}
      {hiddenCount > 0 ? (
        <Button
          variant="unstyled"
          onPress={() => setShowAll(true)}
          data-testid={`metadata-more-pill-${section.id}`}
          className={clsx(PILL_CLASS, 'left-2.5')}
        >
          {t('VIEW_RENDERER.METADATA_MORE_FIELDS', { count: hiddenCount })}
        </Button>
      ) : null}
      {/* … and `vpill` bottom-RIGHT. Absent until the versions read lands, because
          the count comes from `versions.length` — there is no bulk entity metadata
          read to take it from. */}
      {namespace !== null && versionCount !== null ? (
        <Button
          variant="unstyled"
          onPress={() => surface.openVersionHistory(namespace, activeVersion)}
          data-testid={`metadata-versions-pill-${section.id}`}
          className={clsx(PILL_CLASS, 'right-2.5')}
        >
          {t('VIEW_RENDERER.METADATA_VERSIONS_PILL', { count: versionCount })}
        </Button>
      ) : null}
    </div>
  );
}

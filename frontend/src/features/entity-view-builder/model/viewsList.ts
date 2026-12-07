/**
 * The management surface's presentation model: chips, filters, counts, and what is offered.
 *
 * Pure TypeScript, no React and no i18n — every function returns a KEY or an enum member
 * and the components translate. That split is what makes the vocabulary testable: a chip's
 * variant and its label key are decisions about state, and asserting them does not require
 * rendering a table.
 *
 * ## The three vocabularies are separate on purpose
 *
 * `status` is the tenant's lifecycle state. `consumersSee` is what a reader gets. `flags`
 * are the drift plane's conclusions. They are three columns because they disagree — an
 * archived view resolves to the platform default, an unpublished draft resolves to the
 * fallback, and a published view can be clean or flagged — and the disagreement is what an
 * admin opens this surface to find.
 *
 * ## Currency arrived in 3.8, and the silence rules moved with it
 *
 * The first version rendered no "update available" and no "current ✓" anywhere, because the
 * Templates currency read did not exist and inventing either would have been the
 * never-false-flag rule broken in the reassuring direction. That read exists now
 * (`POST /templates/update-availability` through the declared SigV4 seam), so both render — but
 * {@link updateAvailabilityShownInList} still keeps two members silent in the LIST, for the same
 * reason the whole column used to be: a value that cannot inform a row should not occupy it.
 */

import type {
  ConsumersSee,
  GenerationProvenance,
  SourceUpdateAvailability,
  ViewFlag,
  ViewFlagKind,
  ViewLifecycleStatus,
  ViewOverviewItem,
} from '../api/overview';
import type {
  DiffComparand,
  DiffEntryChange,
  DiffEntryKind,
  ReAdoptReasonKey,
} from '../api/templateDiff';

/** The chip variants the primitives offer, narrowed to the ones this surface uses. */
export type ViewChipVariant = 'success' | 'warning' | 'primary' | 'default' | 'danger';

// Status

/**
 * The status chip's variant.
 *
 * `platform-default` is PRIMARY rather than success, and the distinction is the point: a
 * platform seed is a working page, but it is not the tenant's own decision, so it reads as
 * informational rather than as an accomplishment. `none` and `archived` are both neutral —
 * neither is an error, and archived is a designed state.
 */
const STATUS_VARIANT: Record<ViewLifecycleStatus, ViewChipVariant> = {
  published: 'success',
  draft: 'warning',
  'platform-default': 'primary',
  archived: 'default',
  none: 'default',
};

export function statusVariant(status: ViewLifecycleStatus): ViewChipVariant {
  return STATUS_VARIANT[status] ?? 'default';
}

/**
 * The status chip's label key. Counted variants take the version as an interpolation.
 *
 * `none` has its own key rather than reusing an empty state, because "this type has no view
 * anywhere" is a specific fact an admin acts on, not an absence of information.
 */
export function statusLabelKey(status: ViewLifecycleStatus): string {
  return `VIEW_BUILDER.LIST.STATUS.${status.toUpperCase().replace(/-/g, '_')}`;
}

/** The version a status chip should display, or `null` when the status carries none. */
export function statusVersion(item: ViewOverviewItem): number | null {
  if (item.status === 'published') return item.version;
  if (item.status === 'draft') return item.draftNextVersion;
  if (item.status === 'platform-default') return item.platformVersion;
  return null;
}

// Consumers see

/**
 * The resolution dot's tone.
 *
 * `generic-fallback` is neutral, not danger: falling back to the generic entity screen is a
 * designed state (resolution-ladder rung 3) and readers get a working page. Colouring it as a fault
 * would tell an admin to fix something that is not broken — and would make the one column
 * that is always true the most alarming thing on the row.
 */
const CONSUMERS_SEE_TONE: Record<ConsumersSee, ViewChipVariant> = {
  'this-view': 'success',
  'platform-default': 'primary',
  'generic-fallback': 'default',
};

export function consumersSeeTone(value: ConsumersSee): ViewChipVariant {
  return CONSUMERS_SEE_TONE[value] ?? 'default';
}

export function consumersSeeLabelKey(value: ConsumersSee): string {
  return `VIEW_BUILDER.LIST.RESOLUTION.${value.toUpperCase().replace(/-/g, '_')}`;
}

// Flags

/**
 * A flag chip's variant, from the drift plane's own severity — never from its kind.
 *
 * The severity already encodes "is this the tenant admin's to act on", including the case a
 * kind cannot express: the SAME `stale-bindings` conclusion is `attention` on a tenant view
 * and `info` on a platform seed, because no tenant admin can edit a platform seed. Mapping
 * from kind would re-decide that and get it wrong for every platform row.
 */
export function flagVariant(flag: ViewFlag): ViewChipVariant {
  return flag.severity === 'attention' ? 'warning' : 'default';
}

/** A flag chip's label key. Counted kinds interpolate `count`. */
export function flagLabelKey(kind: ViewFlagKind): string {
  return `VIEW_BUILDER.LIST.FLAG.${kind.toUpperCase().replace(/-/g, '_')}`;
}

/** Kinds whose chip carries a number. The others would render "1" beside a singular chip. */
const COUNTED_FLAGS: ReadonlySet<ViewFlagKind> = new Set<ViewFlagKind>([
  'stale-bindings',
  'workflow-missing',
]);

export function flagIsCounted(kind: ViewFlagKind): boolean {
  return COUNTED_FLAGS.has(kind);
}

/**
 * The `◔ Wizard in progress` chip, or `null` when there is no saved wizard.
 *
 * Rendered ALONGSIDE the drift flags rather than as one of them. The server refuses to
 * synthesize a flag for it — `flags` is the drift plane's stored conclusions, verbatim, and
 * a second producer of that list is the failure the design avoids — so the chip
 * is built here from a first-class boolean.
 *
 * `primary`, not `warning`. An in-progress wizard is a STATE, not a defect: colouring it
 * like drift would put unfinished authoring into the same visual bucket as a broken
 * binding, and it does not count toward `needsAttention` either.
 */
export interface WizardChip {
  labelKey: string;
  variant: ViewChipVariant;
  /** Tooltip key — who left it and when, so "resume" is not silently someone else's work. */
  titleKey: string;
}

export function wizardChip(item: ViewOverviewItem): WizardChip | null {
  if (!item.wizardInProgress) return null;
  return {
    labelKey: 'VIEW_BUILDER.LIST.FLAG.WIZARD_IN_PROGRESS',
    variant: 'primary',
    titleKey: 'VIEW_BUILDER.LIST.FLAG.WIZARD_IN_PROGRESS_TITLE',
  };
}

// Lineage

export function provenanceLabelKey(provenance: GenerationProvenance): string {
  return `VIEW_BUILDER.LIST.SOURCE.${provenance.toUpperCase()}`;
}

/**
 * What the Source column says for a row — which is NOT always its provenance.
 *
 * The fold reports the provenance of the TENANT rows, because that is the only place
 * lineage is stored. A row whose status is `platform-default` has no tenant rows at all, so
 * its provenance defaults to `blank` — and rendering that verbatim printed
 * "Blank · tenant-authored" beside a "Platform default" chip, a self-contradicting cell.
 * Found by deploying.
 *
 * So the label is chosen from the STATUS first: a platform default's source is the platform
 * seed (which is what the mockup says too), a type with no view anywhere has no source, and
 * everything else reports the lineage the fold found.
 */
export function sourceLabelKey(item: ViewOverviewItem): string | null {
  if (item.status === 'platform-default') return 'VIEW_BUILDER.LIST.SOURCE.PLATFORM_SEED';
  if (item.status === 'none') return null;
  // A failed currency read makes the LINEAGE unknown too, not just the currency.
  //
  // The fold reports `blank` when Templates gave it nothing — and `blank` renders as
  // "tenant-authored", a confident claim about provenance, on a view that may well have
  // come from a template. The row says `sourceCurrency: 'unknown'` in the same breath,
  // so the two cells contradicted each other. Only a row with NO local lineage evidence
  // is suppressed: one carrying a `sourceTemplate` has a passthrough worth showing even
  // when the live read failed.
  if (item.sourceCurrency === 'unknown' && !item.sourceTemplate) {
    return 'VIEW_BUILDER.LIST.SOURCE.UNKNOWN';
  }
  return provenanceLabelKey(item.generationProvenance);
}

/**
 * The currency indicator's label key.
 *
 * Every member of the vocabulary has its own sentence, including the two pairs that a
 * smaller mapping would collapse: `unavailable` vs `deprecated` (a retired source names its
 * reason; a withdrawn one must not) and `unknown` vs `none` ("we could not ask" vs "there is
 * nothing to ask about"). Collapsing either pair makes an AC unrenderable.
 *
 * An UNRECOGNISED value — a server that grew a seventh member — resolves to `unknown`
 * rather than to a computed key: a raw `VIEW_BUILDER.LIST.CURRENCY.PARTIALLY_CURRENT` on
 * screen is worse than "we could not read this", and "we could not read this" is true.
 */
export function sourceUpdateAvailabilityLabelKey(currency: SourceUpdateAvailability): string {
  return `VIEW_BUILDER.LIST.CURRENCY.${_updateAvailabilitySuffix(currency)}`;
}

/** The known members, so an unrecognised one can degrade instead of leaking a key. */
const UPDATE_AVAILABILITY_MEMBERS: ReadonlySet<string> = new Set<SourceUpdateAvailability>([
  'current',
  'update-available',
  'deprecated',
  'unavailable',
  'none',
  'unknown',
]);

function _updateAvailabilitySuffix(currency: SourceUpdateAvailability): string {
  const known = UPDATE_AVAILABILITY_MEMBERS.has(currency) ? currency : 'unknown';
  return known.toUpperCase().replace(/-/g, '_');
}

/**
 * The currency chip's variant.
 *
 * `update-available` is the only member that nudges (warning); `deprecated` is warning too,
 * because it is a "stop building on this" the admin has to act on eventually. `unavailable`
 * and `unknown` are NEUTRAL rather than danger: neither is the tenant's fault and neither is
 * a fault in their view — treating a failed read as an error would put the loudest colour on
 * the row least likely to need attention.
 */
const UPDATE_AVAILABILITY_VARIANT: Record<SourceUpdateAvailability, ViewChipVariant> = {
  current: 'success',
  'update-available': 'warning',
  deprecated: 'warning',
  unavailable: 'default',
  none: 'default',
  unknown: 'default',
};

export function sourceUpdateAvailabilityVariant(
  currency: SourceUpdateAvailability
): ViewChipVariant {
  return UPDATE_AVAILABILITY_VARIANT[currency] ?? 'default';
}

/**
 * Whether the LIST shows a currency chip for this value.
 *
 * `none` is silent because a locally authored view has no source to be current with, and a
 * chip would invite the reader to look for one. `unknown` is silent because the honest thing
 * to render is nothing: a per-row "unknown" during a Templates outage is a column of noise,
 * and anything shorter would read as reassurance. The panel names the failure once, where
 * the admin is asking about one view.
 *
 * The first version omitted this column entirely — correctly, when `unknown` was the only value the
 * server could produce.
 */
const UPDATE_AVAILABILITY_SHOWN_IN_LIST: ReadonlySet<SourceUpdateAvailability> =
  new Set<SourceUpdateAvailability>(['current', 'update-available', 'deprecated', 'unavailable']);

export function updateAvailabilityShownInList(currency: SourceUpdateAvailability): boolean {
  return UPDATE_AVAILABILITY_SHOWN_IN_LIST.has(currency);
}

/** The short chip label (a word or two), distinct from the panel's full sentence. */
export function sourceUpdateAvailabilityChipKey(currency: SourceUpdateAvailability): string {
  return `VIEW_BUILDER.LIST.CURRENCY_CHIP.${_updateAvailabilitySuffix(currency)}`;
}

// Template drift: the diff and the re-adopt decision

/**
 * A diff entry's leading glyph.
 *
 * `aria-hidden` at the call site, and never the only carrier of the change: the
 * a11y rule is that an option's LABEL is its accessible name, so "+ SECTION" announces as
 * punctuation unless the word rides with it. {@link diffChangeLabelKey} is that word.
 */
export function diffChangeGlyph(change: DiffEntryChange): string {
  switch (change) {
    case 'added':
      return '+';
    case 'removed':
      return '−';
    case 'changed':
      return '~';
  }
}

/** The chip variant for a change: what the update ADDS is neutral, what it REMOVES warns. */
export function diffChangeVariant(change: DiffEntryChange): ViewChipVariant {
  return change === 'removed' ? 'warning' : 'default';
}

/** The spoken word for a change — added / removed / changed, in the reader's language. */
export function diffChangeLabelKey(change: DiffEntryChange): string {
  return `VIEW_BUILDER.LIST.DIFF.CHANGE.${change.toUpperCase()}`;
}

/** The editor's word for the kind of thing that changed: SECTION / BINDING / OPTION. */
export function diffKindLabelKey(kind: DiffEntryKind): string {
  return `VIEW_BUILDER.LIST.DIFF.KIND.${kind.toUpperCase()}`;
}

/**
 * The one-line explanation of a refused re-adopt, keyed by the server's reason.
 *
 * An unrecognised reason falls back to `currencyUnknown`'s sentence rather than to a
 * computed key: the failure mode of the computed version is a raw
 * `VIEW_BUILDER.LIST.READOPT.REASON.SOME_NEW_RULE` rendered to an admin, and "we could
 * not verify this" is both readable and true of a reason this build does not know.
 */
export function readoptReasonLabelKey(reasonKey: ReAdoptReasonKey): string {
  const known = READOPT_REASONS.has(reasonKey) ? reasonKey : 'currencyUnknown';
  return `VIEW_BUILDER.LIST.READOPT.REASON.${known
    .replace(/([a-z])([A-Z])/g, '$1_$2')
    .toUpperCase()}`;
}

const READOPT_REASONS: ReadonlySet<string> = new Set<ReAdoptReasonKey>([
  'noLineage',
  'alreadyCurrent',
  'sourceDeprecated',
  'sourceUnavailable',
  'currencyUnknown',
  'draftInProgress',
  'unsupportedSourcePlane',
  'releaseUnreadable',
  'platformScopeSource',
  'variablesRequired',
]);

/** Which of the tenant's documents the diff compared, said in words rather than inferred. */
export function diffComparandLabelKey(comparand: DiffComparand): string {
  return `VIEW_BUILDER.LIST.DIFF.COMPARAND.${comparand.toUpperCase()}`;
}

// Filters

/** The filter-chip vocabulary. `needs-attention` cuts ACROSS status, deliberately. */
export type ViewsFilter = 'all' | 'published' | 'draft' | 'needs-attention' | 'archived';

export const VIEWS_FILTERS: readonly ViewsFilter[] = [
  'all',
  'published',
  'draft',
  'needs-attention',
  'archived',
] as const;

/**
 * Whether a row survives a filter.
 *
 * `draft` matches a type with a draft in ANY status — including a published view with a
 * draft in progress. That is the useful reading: an admin filtering for drafts is looking
 * for unfinished work, and the most important unfinished work sits on top of a live page.
 * Matching only `status === 'draft'` would hide exactly those.
 *
 * `needs-attention` is the drift plane's own boolean, so it cannot drift from the chips.
 */
export function matchesFilter(item: ViewOverviewItem, filter: ViewsFilter): boolean {
  switch (filter) {
    case 'all':
      return true;
    case 'published':
      return item.status === 'published';
    case 'draft':
      return item.hasDraft;
    case 'needs-attention':
      return item.needsAttention;
    case 'archived':
      return item.status === 'archived';
  }
}

/** Every filter's count, computed in one pass over the whole set. */
export function filterCounts(items: ViewOverviewItem[]): Record<ViewsFilter, number> {
  const counts = {
    all: 0,
    published: 0,
    draft: 0,
    'needs-attention': 0,
    archived: 0,
  } as Record<ViewsFilter, number>;
  for (const item of items) {
    for (const filter of VIEWS_FILTERS) {
      if (matchesFilter(item, filter)) counts[filter] += 1;
    }
  }
  return counts;
}

/** The header's summary numbers: how many types, how many are the tenant's, how many hurt. */
export interface ViewsSummary {
  types: number;
  tenantViews: number;
  needsAttention: number;
}

export function summarize(items: ViewOverviewItem[]): ViewsSummary {
  return {
    types: items.length,
    // A tenant view is one this tenant published or is drafting — a platform default is not
    // theirs, which is the number the header is about.
    tenantViews: items.filter(
      (item) => item.status === 'published' || item.status === 'draft' || item.status === 'archived'
    ).length,
    needsAttention: items.filter((item) => item.needsAttention).length,
  };
}

// What the surface may offer for a row

/**
 * Why an action is unavailable, or `null` when it is offered.
 *
 * A REASON rather than a boolean, because this feature has shipped a dead affordance six
 * times and the fix each time was the same: a disabled control has to say why, or an author
 * reads it as broken. The keys resolve to one-line explanations.
 */
export type DisabledReason = string | null;

/** Every manage action's availability for one row, decided in one place. */
export interface RowAffordances {
  edit: DisabledReason;
  preview: DisabledReason;
  archive: DisabledReason;
  /** "Delete" is the DRAFT discard — there is no hard-delete route, by contract. */
  discardDraft: DisabledReason;
  rollback: DisabledReason;
  create: DisabledReason;
  /** Pick up saved wizard answers. Needs answers to exist. */
  resumeWizard: DisabledReason;
  /** Throw saved answers away. Destroys no view — see the reason keys. */
  discardWizard: DisabledReason;
  /**
   * Customize the platform default through the wizard (the AC's
   * template-clone-with-guided-setup entry point).
   *
   * The same door as `create` — a tenant's first view for a type — reached from the row that
   * is currently RESOLVING to a platform seed, which is the one place "clone and adapt" is
   * the action an admin came for. Offered only there: on a type with no view at all there is
   * nothing to clone, and on a type with its own view there is nothing to clone INTO.
   */
  cloneWithWizard: DisabledReason;
}

const REASON = {
  NO_WRITE: 'VIEW_BUILDER.LIST.DISABLED.NO_WRITE',
  NO_PUBLISH: 'VIEW_BUILDER.LIST.DISABLED.NO_PUBLISH',
  PLATFORM_VIEW: 'VIEW_BUILDER.LIST.DISABLED.PLATFORM_VIEW',
  NOTHING_PUBLISHED: 'VIEW_BUILDER.LIST.DISABLED.NOTHING_PUBLISHED',
  NO_DRAFT: 'VIEW_BUILDER.LIST.DISABLED.NO_DRAFT',
  NO_HISTORY: 'VIEW_BUILDER.LIST.DISABLED.NO_HISTORY',
  PUBLISHED_NOT_DELETABLE: 'VIEW_BUILDER.LIST.DISABLED.PUBLISHED_NOT_DELETABLE',
  ALREADY_EXISTS: 'VIEW_BUILDER.LIST.DISABLED.ALREADY_EXISTS',
  TYPE_MISSING: 'VIEW_BUILDER.LIST.DISABLED.TYPE_MISSING',
  NO_WIZARD: 'VIEW_BUILDER.LIST.DISABLED.NO_WIZARD',
  NO_PLATFORM_DEFAULT: 'VIEW_BUILDER.LIST.DISABLED.NO_PLATFORM_DEFAULT',
} as const;

export interface AffordanceGrants {
  canUpdate: boolean;
  canPublish: boolean;
  canCreate: boolean;
  canDelete: boolean;
}

/**
 * What a row offers, and why it does not.
 *
 * ## Delete is the draft discard, and that is not a compromise
 *
 * There is no hard-delete route for a view, by design: the mockup states the rule in prose
 * — "an active published view can't be hard-deleted" — and the API has only
 * `DELETE /entity-views/{id}/draft`. So the destructive action a row can offer is
 * discarding the draft, enabled exactly when a draft exists, and a published row explains
 * that history and lineage tombstones are kept rather than offering a control that would
 * have to fail.
 *
 * ## Editing a platform default creates the tenant's OWN view
 *
 * It is not blocked. Opening the editor on a type whose only view is a platform seed is how
 * a tenant customizes it, so `edit` is offered — the create entry points and the
 * edit affordance are the same door, and disabling it here would leave a tenant unable to
 * override a seed from the surface built to govern them.
 */
export function rowAffordances(item: ViewOverviewItem, grants: AffordanceGrants): RowAffordances {
  const hasTenantView = item.status !== 'platform-default' && item.status !== 'none';
  return {
    edit: !grants.canUpdate ? REASON.NO_WRITE : !item.typePresent ? REASON.TYPE_MISSING : null,
    // Preview reads; it needs something to read. A type with no view of its own has
    // nothing to preview that the reader's own page does not already show.
    preview: hasTenantView || item.status === 'platform-default' ? null : REASON.NOTHING_PUBLISHED,
    archive: !grants.canPublish
      ? REASON.NO_PUBLISH
      : item.status !== 'published'
        ? REASON.NOTHING_PUBLISHED
        : null,
    discardDraft: !grants.canDelete
      ? REASON.NO_WRITE
      : !item.hasDraft
        ? item.status === 'published'
          ? REASON.PUBLISHED_NOT_DELETABLE
          : REASON.NO_DRAFT
        : null,
    // Rollback needs a version that is not the live one, and the two ways it can be
    // unavailable read differently. With ONE version, that version is what is being served
    // and there is nowhere to go; with NONE, nothing has ever been published. Collapsing
    // them printed "there is only one published version" beside "no published versions
    // yet" — observed on a live account.
    rollback: !grants.canPublish
      ? REASON.NO_PUBLISH
      : item.versionCount === 0
        ? REASON.NOTHING_PUBLISHED
        : item.versionCount === 1
          ? REASON.NO_HISTORY
          : null,
    create: !grants.canCreate
      ? REASON.NO_WRITE
      : !item.typePresent
        ? REASON.TYPE_MISSING
        : hasTenantView
          ? REASON.ALREADY_EXISTS
          : null,
    // Resume is offered whenever answers exist — INCLUDING on a type that already has a
    // view. `create` is disabled there (ALREADY_EXISTS) and that is right for a fresh
    // start, but saved answers are work the author already did, and the only way to act
    // on them is to open the wizard; the wizard itself then offers open-existing /
    // discard-and-recreate against the draft. Hiding resume there would leave a row
    // wearing a `◔ Wizard in progress` chip with nothing to click, which is the dead
    // affordance this whole type exists to prevent.
    resumeWizard: !grants.canCreate
      ? REASON.NO_WRITE
      : !item.wizardInProgress
        ? REASON.NO_WIZARD
        : !item.typePresent
          ? REASON.TYPE_MISSING
          : null,
    // Discard needs only `create`, matching the server: the WIZARD row holds ANSWERS, so
    // abandoning one destroys no view, no version and no draft. Gating it on `canDelete`
    // would make walking away from a wizard need a lifecycle-destructive capability.
    discardWizard: !grants.canCreate
      ? REASON.NO_WRITE
      : !item.wizardInProgress
        ? REASON.NO_WIZARD
        : null,
    cloneWithWizard: !grants.canCreate
      ? REASON.NO_WRITE
      : !item.typePresent
        ? REASON.TYPE_MISSING
        : item.status !== 'platform-default'
          ? hasTenantView
            ? REASON.ALREADY_EXISTS
            : REASON.NO_PLATFORM_DEFAULT
          : null,
  };
}

/**
 * Every key the wizard's model can PRODUCE exists in both locales.
 *
 * ## Why this file exists
 *
 * The feature's suites mock `useI18n` with a key echo, deliberately — asserting English
 * would turn a wording change into a regression. The cost is that NO component test can see
 * a missing translation: the surface renders the key, the assertion matches the key, and the
 * author reads `VIEW_BUILDER.WIZARD.SIGNAL.CHROME` on screen. The i18n parity suite does not
 * catch it either, because it compares `en` against `fr` and a key missing from both is
 * consistent.
 *
 * That is not hypothetical: the fix that stopped the graph launcher claiming a signal it did
 * not have introduced `SIGNAL_CHROME`, and the raw key shipped on the review step of every
 * event and media plan. Three more keys were missing on paths the same round of fixes had
 * just made reachable.
 *
 * The Schema Builder hand-off offer and supersede acknowledgment are covered here for the same
 * reason: their suites mock `t` too.
 *
 * So this suite closes the loop from the other end: it enumerates the model's key-DERIVING
 * functions over their real vocabularies — the server's own enums, restated here on purpose
 * so a new member has to be added in both places — and asserts every result resolves in `en`
 * and `fr`. A key mapping is the one thing this model can get wrong that a user would feel.
 */

import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/entities.json';
import fr from '@/i18n/locales/fr/entities.json';
import type { WizardCannotBind, WizardPlanSection } from '../../api/wizard';
import { handoffActionLabelKey } from '../handoff';
import { rebuildRefusalKey } from '../generationProvenance';
import {
  archetypeLabelKey,
  cannotBindOutcomeKey,
  cannotBindReasonKey,
  componentLabelKey,
  excludedReasonKey,
  generationReport,
  sectionChip,
  signalLabelKey,
  startingPointLabelKey,
  stepLabelKey,
  WIZARD_STEPS,
} from '../wizard';

/** `domain/view_generation.GENERATION_OUTCOMES` — restated here on purpose. */
const GENERATION_OUTCOMES = [
  'generated',
  'repaired',
  'fell-back-invalid',
  'fell-back-unparseable',
  'model-unavailable',
  'stale-restart-exhausted',
];

/** `domain/wizard_rules.py` — the signal vocabulary, kebab on the wire. */
const SIGNALS = [
  'geo-field',
  'temporal-field',
  'interval-fields',
  'hierarchy-contract',
  'participant-relationships',
  'relationship-reach',
  'asset-plane',
  'baseline',
  'chrome',
];

/** `domain/wizard_rules.py` — the hidden-reason and can't-bind reason keys, camel on the wire. */
const REASONS = [
  'noGeoField',
  'noTemporalField',
  'noIntervalFields',
  'noHierarchyContract',
  'relationshipNotAvailable',
  'fieldsNotAvailable',
  'fieldSetUnknown',
  'relationshipCatalogUnknown',
  'referenceNotCarried',
  'titleFieldNotDeclared',
];

/** `WizardPlan.cannot_bind()` — the outcome vocabulary. */
const OUTCOMES = ['hidden', 'reference-removed', 'publish-blocked'];

/** `domain/view_semantics.py` — every component a section can declare. */
const COMPONENTS = [
  'metadata-table',
  'field-group',
  'asset-gallery',
  'asset-table',
  'relationship-list',
  'relationship-table',
  'sequence-strip',
  'hierarchy-cards',
  'timeline',
  'map',
  'graph-launcher',
  'help-block',
];

/** `wizard_rules.EXCLUDED_REASON_*`. */
const EXCLUDED_REASONS = ['graphExplorationNotWanted'];

/** `model/handoff.ts` — the Schema Builder hand-off actions. */
const HANDOFF_ACTIONS = ['create-view', 'edit-existing', 'start-new-draft', 'decline'] as const;

/** Keys the model does not derive but the review step and the CTA reach for by hand. */
const LITERAL_KEYS = [
  'VIEW_BUILDER.WIZARD.TITLE',
  'VIEW_BUILDER.WIZARD.NEXT',
  'VIEW_BUILDER.WIZARD.BACK',
  'VIEW_BUILDER.WIZARD.CHANGE',
  'VIEW_BUILDER.WIZARD.CREATE',
  'VIEW_BUILDER.WIZARD.CANCEL',
  'VIEW_BUILDER.WIZARD.SAVE_LATER',
  'VIEW_BUILDER.WIZARD.STEPPER_ARIA',
  'VIEW_BUILDER.WIZARD.PLAN_FAILED',
  'VIEW_BUILDER.WIZARD.PATH.UNCONFIGURED_TAG',
  // The AI path's own copy. `GENERATE.OUTCOME.*` is reached through
  // `generationReport`, which is exercised separately; these are the literals the review
  // step and the CTA read by hand.
  'VIEW_BUILDER.WIZARD.GENERATE.CTA',
  'VIEW_BUILDER.WIZARD.GENERATE.FAILED',
  'VIEW_BUILDER.WIZARD.GENERATE.NOTICE_TITLE',
  'VIEW_BUILDER.WIZARD.GENERATE.NOTICE_BODY',
  'VIEW_BUILDER.WIZARD.GENERATE.NOTICE_TOGGLES',
  // The provenance panel's literals and the rebuild section's. `RESIDUAL` is a
  // PLURAL key (`_one`/`_other`), so it is asserted through the resolver below rather than here:
  // i18next stores no bare `RESIDUAL`, and a literal assertion on it would be a false red.
  'VIEW_BUILDER.PROVENANCE.TITLE',
  'VIEW_BUILDER.PROVENANCE.BY_MODEL',
  'VIEW_BUILDER.PROVENANCE.BY_RULES',
  'VIEW_BUILDER.PROVENANCE.CLAIMS_TITLE',
  'VIEW_BUILDER.PROVENANCE.CLAIMS_CAVEAT',
  'VIEW_BUILDER.PROVENANCE.CONFIDENCE',
  'VIEW_BUILDER.PROVENANCE.RATIONALE',
  'VIEW_BUILDER.PROVENANCE.ASSUMPTIONS',
  'VIEW_BUILDER.PROVENANCE.QUESTIONS',
  'VIEW_BUILDER.PROVENANCE.FACT.MODEL',
  'VIEW_BUILDER.PROVENANCE.FACT.GENERATED_AT',
  'VIEW_BUILDER.PROVENANCE.FACT.INVOCATIONS',
  'VIEW_BUILDER.PROVENANCE.FACT.RESTARTS',
  'VIEW_BUILDER.PROVENANCE.FACT.ARCHETYPE',
  'VIEW_BUILDER.PROVENANCE.FACT.TOKENS',
  'VIEW_BUILDER.PROVENANCE.FACT.FINGERPRINT',
  'VIEW_BUILDER.PROVENANCE.RESIDUAL_one',
  'VIEW_BUILDER.PROVENANCE.RESIDUAL_other',
  'VIEW_BUILDER.REBUILD.TITLE',
  'VIEW_BUILDER.REBUILD.BODY',
  'VIEW_BUILDER.REBUILD.ACTION',
  'VIEW_BUILDER.REBUILD.ACCEPT',
  'VIEW_BUILDER.REBUILD.ACCEPTED',
  'VIEW_BUILDER.REBUILD.ACCEPT_FAILED',
  'VIEW_BUILDER.REBUILD.ACCEPT_REFUSED',
  'VIEW_BUILDER.REBUILD.DISCARD',
  'VIEW_BUILDER.REBUILD.DISCARDED',
  'VIEW_BUILDER.REBUILD.DISCARD_FAILED',
  'VIEW_BUILDER.REBUILD.FAILED',
  'VIEW_BUILDER.REBUILD.FAILED_WITH',
  'VIEW_BUILDER.REBUILD.IDENTICAL',
  'VIEW_BUILDER.REBUILD.NEEDS_UPDATE',
  'VIEW_BUILDER.REBUILD.NO_COMPARAND',
  'VIEW_BUILDER.REBUILD.COMPARED_DRAFT',
  'VIEW_BUILDER.REBUILD.COMPARED_ACTIVE',
  'VIEW_BUILDER.WIZARD.ARCHETYPE.RULES_DECIDE',
  'VIEW_BUILDER.WIZARD.PRIORITIES.NONE',
  'VIEW_BUILDER.WIZARD.PRIORITIES.TITLE',
  'VIEW_BUILDER.WIZARD.PRIORITIES.SUBTITLE',
  'VIEW_BUILDER.WIZARD.PRIORITIES.MOVE_UP',
  'VIEW_BUILDER.WIZARD.PRIORITIES.MOVE_DOWN',
  'VIEW_BUILDER.WIZARD.START.TITLE',
  'VIEW_BUILDER.WIZARD.START.SUBTITLE',
  'VIEW_BUILDER.WIZARD.KIND.TITLE',
  'VIEW_BUILDER.WIZARD.KIND.SUBTITLE',
  'VIEW_BUILDER.WIZARD.USAGE.TITLE',
  'VIEW_BUILDER.WIZARD.USAGE.SUBTITLE',
  'VIEW_BUILDER.WIZARD.USAGE.SCANNING_LABEL',
  'VIEW_BUILDER.WIZARD.USAGE.SCANNING_HELP',
  'VIEW_BUILDER.WIZARD.USAGE.SCANNING_ON',
  'VIEW_BUILDER.WIZARD.USAGE.SCANNING_OFF',
  'VIEW_BUILDER.WIZARD.USAGE.GRAPH_LABEL',
  'VIEW_BUILDER.WIZARD.USAGE.GRAPH_HELP',
  'VIEW_BUILDER.WIZARD.USAGE.GRAPH_ON',
  'VIEW_BUILDER.WIZARD.USAGE.GRAPH_OFF',
  'VIEW_BUILDER.WIZARD.GATE.FORBIDDEN_TITLE',
  'VIEW_BUILDER.WIZARD.GATE.FORBIDDEN_BODY',
  'VIEW_BUILDER.WIZARD.HANDOFF.SCHEMA_BUILDER',
  'VIEW_BUILDER.WIZARD.HANDOFF.CLONE',
  'VIEW_BUILDER.WIZARD.CTA.NOTE',
  'VIEW_BUILDER.WIZARD.CTA.NOT_INSTANTIABLE',
  'VIEW_BUILDER.WIZARD.CTA.NOTHING_INCLUDED',
  'VIEW_BUILDER.WIZARD.CTA.PLAN_STALE',
  'VIEW_BUILDER.WIZARD.CTA.DRAFT_EXISTS',
  'VIEW_BUILDER.WIZARD.CTA.NO_CONTENT_SECTION',
  'VIEW_BUILDER.WIZARD.CTA.TITLE_UNBOUND',
  'VIEW_BUILDER.WIZARD.REVIEW.TITLE',
  'VIEW_BUILDER.WIZARD.REVIEW.SUBTITLE',
  'VIEW_BUILDER.WIZARD.REVIEW.ARCHETYPE',
  'VIEW_BUILDER.WIZARD.REVIEW.OVERRIDE',
  'VIEW_BUILDER.WIZARD.REVIEW.DECIDING_SIGNALS',
  'VIEW_BUILDER.WIZARD.REVIEW.PRECEDENCE',
  'VIEW_BUILDER.WIZARD.REVIEW.BASE_SELECT_ARIA',
  'VIEW_BUILDER.WIZARD.REVIEW.SECTIONS',
  'VIEW_BUILDER.WIZARD.REVIEW.SECTIONS_ORDER_NOTE',
  'VIEW_BUILDER.WIZARD.REVIEW.HEADER_ROW',
  'VIEW_BUILDER.WIZARD.REVIEW.HEADER_ROW_NOTE',
  'VIEW_BUILDER.WIZARD.REVIEW.HEADER_UNBINDABLE',
  'VIEW_BUILDER.WIZARD.REVIEW.ALWAYS',
  'VIEW_BUILDER.WIZARD.REVIEW.HIDDEN_NOTE',
  'VIEW_BUILDER.WIZARD.REVIEW.HIDDEN_LOCKED',
  'VIEW_BUILDER.WIZARD.REVIEW.EXCLUDED_LOCKED',
  'VIEW_BUILDER.WIZARD.REVIEW.REBOUND',
  'VIEW_BUILDER.WIZARD.REVIEW.DROPPED',
  'VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA',
  'VIEW_BUILDER.WIZARD.REVIEW.PROFILES',
  'VIEW_BUILDER.WIZARD.REVIEW.NO_PROFILES',
  'VIEW_BUILDER.WIZARD.REVIEW.GRAPH',
  'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_ON',
  'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF',
  'VIEW_BUILDER.WIZARD.REVIEW.WHY',
  'VIEW_BUILDER.WIZARD.REVIEW.CANNOT_BIND',
  'VIEW_BUILDER.WIZARD.REVIEW.UNRESOLVED',
  'VIEW_BUILDER.WIZARD.REVIEW.STALE_PRIORITIES',
  'VIEW_BUILDER.WIZARD.RESUME.TITLE',
  'VIEW_BUILDER.WIZARD.RESUME.BODY',
  'VIEW_BUILDER.WIZARD.RESUME.FRESH_TITLE',
  'VIEW_BUILDER.WIZARD.RESUME.FRESH_BODY',
  'VIEW_BUILDER.WIZARD.RESUME.DRAFT_EXISTS_TITLE',
  'VIEW_BUILDER.WIZARD.RESUME.DRAFT_EXISTS_BODY',
  'VIEW_BUILDER.WIZARD.RESUME.DRAFT_FROM_WIZARD_BODY',
  'VIEW_BUILDER.WIZARD.RESUME.CONTINUE',
  'VIEW_BUILDER.WIZARD.RESUME.OPEN_EXISTING_DRAFT',
  'VIEW_BUILDER.WIZARD.RESUME.DISCARD_AND_RECREATE',
  'VIEW_BUILDER.WIZARD.RESUME.DISCARD',
  'VIEW_BUILDER.WIZARD.RESUME.READ_FAILED_TITLE',
  'VIEW_BUILDER.WIZARD.RESUME.READ_FAILED_BODY',
  'VIEW_BUILDER.WIZARD.TOAST.CREATED',
  'VIEW_BUILDER.WIZARD.TOAST.CREATE_FAILED',
  'VIEW_BUILDER.WIZARD.TOAST.CREATE_REFUSED',
  'VIEW_BUILDER.WIZARD.TOAST.SAVED',
  'VIEW_BUILDER.WIZARD.TOAST.SAVE_FAILED',
  'VIEW_BUILDER.WIZARD.TOAST.DISCARDED',
  'VIEW_BUILDER.WIZARD.TOAST.DISCARD_FAILED',
  // The management surface's wizard vocabulary (same round of work).
  'VIEW_BUILDER.LIST.FLAG.WIZARD_IN_PROGRESS',
  'VIEW_BUILDER.LIST.FLAG.WIZARD_IN_PROGRESS_TITLE',
  'VIEW_BUILDER.LIST.DISABLED.NO_WIZARD',
  'VIEW_BUILDER.LIST.DISABLED.NO_PLATFORM_DEFAULT',
  'VIEW_BUILDER.LIST.PANEL.CREATE',
  'VIEW_BUILDER.LIST.PANEL.START_WIZARD',
  'VIEW_BUILDER.LIST.PANEL.RESUME_WIZARD',
  'VIEW_BUILDER.LIST.PANEL.DISCARD_WIZARD',
  'VIEW_BUILDER.LIST.PANEL.CLONE_WITH_WIZARD',
  'VIEW_BUILDER.LIST.PANEL.CLONE_NOTE',
  'VIEW_BUILDER.LIST.PANEL.WIZARD_SAVED',
  // The Schema Builder hand-off and the supersede acknowledgment.
  'VIEW_BUILDER.HANDOFF.CREATE_TITLE',
  'VIEW_BUILDER.HANDOFF.CREATE_BODY',
  'VIEW_BUILDER.HANDOFF.HAS_VIEW_TITLE',
  'VIEW_BUILDER.HANDOFF.HAS_VIEW_BODY',
  'VIEW_BUILDER.HANDOFF.HAS_DRAFT_TITLE',
  'VIEW_BUILDER.HANDOFF.HAS_DRAFT_BODY',
  'VIEW_BUILDER.HANDOFF.UNKNOWN_TITLE',
  'VIEW_BUILDER.HANDOFF.UNKNOWN_BODY',
  'VIEW_BUILDER.SUPERSEDE.TITLE',
  'VIEW_BUILDER.SUPERSEDE.BODY',
  'VIEW_BUILDER.SUPERSEDE.REVERSIBLE',
  'VIEW_BUILDER.SUPERSEDE.CONFIRM',
  'VIEW_BUILDER.SUPERSEDE.CANCEL',
];

function section(overrides: Partial<WizardPlanSection> = {}): WizardPlanSection {
  return {
    sectionId: 's',
    component: 'timeline',
    signal: 'interval-fields',
    hidden: false,
    excludedByAnswer: false,
    includedByDefault: true,
    isContent: true,
    ...overrides,
  };
}

function cannotBind(overrides: Partial<WizardCannotBind> = {}): WizardCannotBind {
  return { sectionId: 's', component: 'map', outcome: 'hidden', ...overrides };
}

/** Every key the model derives, plus the literals the components reach for by hand. */
function everyKey(): string[] {
  return [
    ...WIZARD_STEPS.map(stepLabelKey),
    ...(['blank', 'template', 'ai'] as const).map(startingPointLabelKey),
    ...(['event', 'media', 'hierarchy', 'custom'] as const).map(archetypeLabelKey),
    ...SIGNALS.map(signalLabelKey),
    ...COMPONENTS.map(componentLabelKey),
    ...REASONS.map(
      (reason) => sectionChip(section({ hidden: true, hiddenReason: reason })).labelKey
    ),
    // A hidden section with NO reason still has to render something.
    sectionChip(section({ hidden: true })).labelKey,
    ...REASONS.map((reason) => cannotBindReasonKey(cannotBind({ reason }))),
    cannotBindReasonKey(cannotBind()),
    ...OUTCOMES.map((outcome) => cannotBindOutcomeKey(cannotBind({ outcome }))),
    ...EXCLUDED_REASONS.map((reason) =>
      excludedReasonKey(section({ excludedByAnswer: true, excludedReason: reason }))
    ),
    excludedReasonKey(section({ excludedByAnswer: true })),
    ...HANDOFF_ACTIONS.map(handoffActionLabelKey),
    // Every outcome the server can report, plus the unknown-outcome floor a
    // seventh one would land on.
    ...GENERATION_OUTCOMES.map((outcome) => generationReport({ outcome, usedModel: false }).key),
    // Every rebuild refusal the SERVER can report — the vocabulary of
    // `ENTITYVIEW-042.details.reason`, restated here so a new reason has to be translated rather
    // than only added — plus the unknown-reason floor.
    ...(['template', 'no-recipe', 'answers-unavailable', 'invented-later'] as const)
      .map((reason) => rebuildRefusalKey(reason))
      .filter((key): key is string => key !== null),
    generationReport({ outcome: 'something-new', usedModel: false }).key,
    ...LITERAL_KEYS,
  ];
}

function resolve(bundle: unknown, key: string): unknown {
  return key
    .split('.')
    .reduce<unknown>(
      (node, part) =>
        typeof node === 'object' && node !== null
          ? (node as Record<string, unknown>)[part]
          : undefined,
      bundle
    );
}

describe('the wizard vocabulary is translated', () => {
  const keys = [...new Set(everyKey())];

  it('enumerates a real vocabulary, not an empty list', () => {
    // Guards the guard: an `everyKey()` that returned nothing would make every assertion
    // below vacuously true.
    expect(keys.length).toBeGreaterThan(120);
  });

  it.each(keys)('%s resolves in en', (key) => {
    expect(typeof resolve(en, key)).toBe('string');
  });

  it.each(keys)('%s resolves in fr', (key) => {
    // Both locales, because a key missing from BOTH is consistent — which is exactly why the
    // en↔fr parity suite could not see the four keys this file was written for.
    expect(typeof resolve(fr, key)).toBe('string');
  });
});

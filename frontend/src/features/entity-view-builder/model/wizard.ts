/**
 * The wizard's presentation model: steps, answer summaries, chips, and the two decisions
 * the surface must not improvise.
 *
 * Pure TypeScript. No React, no i18n: every function returns a KEY or an enum member and
 * the components translate, exactly like `viewsList.ts`. The reason is the same one — a
 * model that formatted English could not be table-tested, and its assertions would turn a
 * wording change into a regression.
 *
 * ## What lives here rather than in the component
 *
 * Three things, and each is here because a component that decided it inline would decide it
 * differently the second time:
 *
 * 1. **Step completeness.** Which steps are done is derived from the ANSWERS, not tracked
 *    as a separate cursor. A cursor and a set of answers are two sources of truth for the
 *    same fact, and they diverge the first time an author goes back and changes something.
 * 2. **The resume decision.** Saved answers plus an existing draft is a three-way choice
 *    (open the draft / start over / just keep going), and which options are legitimate
 *    depends on facts only the server knows. {@link resumeDecision} maps them once.
 * 3. **The CTA note.** It states a COUNT and a claim about validity, and both have to come
 *    from the plan rather than from what the surface happens to be rendering.
 *
 * ## The determinism line is not decoration
 *
 * The wizard promises that identical inputs produce identical drafts, and the review step
 * says so out loud. {@link ctaNote} and the explanation the server assembles are the two
 * halves of that statement; neither may claim more than the plan supports, which is why
 * `instantiable` gates the CTA rather than a local check on section count.
 */

import type {
  WizardAnswers,
  WizardArchetype,
  WizardCannotBind,
  WizardPlan,
  WizardPlanSection,
  WizardProgress,
  WizardStartingPoint,
} from '../api/wizard';

// The five steps

/**
 * The wizard's steps, in order (the key mockup's stepper).
 *
 * Five, and the last is REVIEW rather than "create": the draft is created by the CTA on the
 * review step, so a sixth step would be a screen with nothing on it. The four before it are
 * the mockup's own: starting point, what kind of thing, what matters first, how it is used.
 */
export const WIZARD_STEPS = ['start', 'kind', 'priorities', 'usage', 'review'] as const;

export type WizardStep = (typeof WIZARD_STEPS)[number];

export const FIRST_WIZARD_STEP: WizardStep = 'start';
export const REVIEW_WIZARD_STEP: WizardStep = 'review';

/** A step's index, or `-1` for a string that is not a step (a stored resume hint). */
export function stepIndex(step: string): number {
  return (WIZARD_STEPS as readonly string[]).indexOf(step);
}

/** The step to resume on. Falls back to the first step for an unknown hint. */
export function resumeStep(step: string | null | undefined): WizardStep {
  const index = stepIndex(step ?? '');
  return index >= 0 ? WIZARD_STEPS[index] : FIRST_WIZARD_STEP;
}

export function nextStep(step: WizardStep): WizardStep {
  const index = stepIndex(step);
  return WIZARD_STEPS[Math.min(index + 1, WIZARD_STEPS.length - 1)];
}

export function previousStep(step: WizardStep): WizardStep {
  const index = stepIndex(step);
  return WIZARD_STEPS[Math.max(index - 1, 0)];
}

export function stepLabelKey(step: WizardStep): string {
  return `VIEW_BUILDER.WIZARD.STEP.${step.toUpperCase()}`;
}

/**
 * How a step renders in the stepper: done, current, or ahead.
 *
 * Derived from position, not from a visited set. "Done" here means "behind the cursor",
 * which is the honest reading when every step has a default answer — the mockup shows all
 * four earlier steps ticked with their answers summarized, and an author who skipped
 * straight to review did answer them, with the defaults.
 */
export type StepState = 'done' | 'current' | 'ahead';

export function stepState(step: WizardStep, current: WizardStep): StepState {
  const at = stepIndex(step);
  const cursor = stepIndex(current);
  if (at < cursor) return 'done';
  if (at === cursor) return 'current';
  return 'ahead';
}

// The editable answer summaries in the stepper

/**
 * One stepper row's summary of its own answer.
 *
 * `valueKeys` are i18n keys and `values` are literal strings the surface must NOT translate
 * (section ids, an archetype the rules named). Keeping them apart is the whole point: a
 * section id run through `t()` renders the key.
 */
export interface AnswerSummary {
  step: WizardStep;
  labelKey: string;
  valueKeys: string[];
  values: string[];
}

export function startingPointLabelKey(value: WizardStartingPoint): string {
  return `VIEW_BUILDER.WIZARD.PATH.${value.toUpperCase()}`;
}

export function archetypeLabelKey(archetype: WizardArchetype): string {
  return `VIEW_BUILDER.WIZARD.ARCHETYPE.${archetype.toUpperCase()}`;
}

/**
 * The four answer summaries the stepper shows, each with its own Change affordance.
 *
 * Built from the answers alone, so a summary cannot describe an answer the wizard is not
 * holding. The review step has no summary — it IS the summary.
 */
export function answerSummaries(answers: WizardAnswers): AnswerSummary[] {
  return [
    {
      step: 'start',
      labelKey: stepLabelKey('start'),
      valueKeys: [startingPointLabelKey(answers.startingPoint)],
      values: [],
    },
    {
      step: 'kind',
      labelKey: stepLabelKey('kind'),
      valueKeys: [
        answers.kind
          ? archetypeLabelKey(answers.kind)
          : 'VIEW_BUILDER.WIZARD.ARCHETYPE.RULES_DECIDE',
      ],
      values: [],
    },
    {
      step: 'priorities',
      labelKey: stepLabelKey('priorities'),
      valueKeys: answers.priorities.length === 0 ? ['VIEW_BUILDER.WIZARD.PRIORITIES.NONE'] : [],
      values: answers.priorities,
    },
    {
      step: 'usage',
      labelKey: stepLabelKey('usage'),
      valueKeys: [
        answers.scanning
          ? 'VIEW_BUILDER.WIZARD.USAGE.SCANNING_ON'
          : 'VIEW_BUILDER.WIZARD.USAGE.SCANNING_OFF',
        answers.graph
          ? 'VIEW_BUILDER.WIZARD.USAGE.GRAPH_ON'
          : 'VIEW_BUILDER.WIZARD.USAGE.GRAPH_OFF',
      ],
      values: [],
    },
  ];
}

// The review step's chips and rows

export type SignalChipVariant = 'signal' | 'warning';

/** A schema-signal chip: which signal, and whether it is a signal or its absence. */
export interface SignalChip {
  labelKey: string;
  variant: SignalChipVariant;
}

/**
 * The chip for one planned section row.
 *
 * A section that is rule-hidden wears its HIDDEN REASON, not its signal — the mockup's
 * `⚠ no signal` row. That is the useful chip: the signal on a hidden section is the one the
 * rules looked for and did not find, so rendering it as a green signal chip would claim the
 * type has something it does not.
 */
export function sectionChip(section: WizardPlanSection): SignalChip {
  if (section.hidden) {
    return {
      labelKey: `VIEW_BUILDER.WIZARD.HIDDEN_REASON.${screamingSnake(section.hiddenReason ?? 'unknown')}`,
      variant: 'warning',
    };
  }
  return { labelKey: signalLabelKey(section.signal), variant: 'signal' };
}

export function signalLabelKey(signal: string): string {
  return `VIEW_BUILDER.WIZARD.SIGNAL.${screamingSnake(signal)}`;
}

export function componentLabelKey(component: string): string {
  return `VIEW_BUILDER.WIZARD.COMPONENT.${screamingSnake(component)}`;
}

export function cannotBindReasonKey(row: WizardCannotBind): string {
  return `VIEW_BUILDER.WIZARD.HIDDEN_REASON.${screamingSnake(row.reason ?? 'unknown')}`;
}

export function cannotBindOutcomeKey(row: WizardCannotBind): string {
  return `VIEW_BUILDER.WIZARD.OUTCOME.${screamingSnake(row.outcome)}`;
}

export function excludedReasonKey(section: WizardPlanSection): string {
  return `VIEW_BUILDER.WIZARD.EXCLUDED_REASON.${screamingSnake(section.excludedReason ?? 'unknown')}`;
}

/**
 * `camelCase` / `kebab-case` / `snake_case` → `SCREAMING_SNAKE_CASE`.
 *
 * One converter, because the vocabularies it is applied to come from three different server
 * modules (signals are kebab, hidden reasons are camel, components are kebab) and three
 * local conversions would each get one of them wrong.
 */
function screamingSnake(value: string): string {
  return value
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[-\s]+/g, '_')
    .toUpperCase();
}

// The include toggles

/**
 * The initial include state for every plan row.
 *
 * From the plan, not from a local default: a rule-hidden section starts OFF (the mockup's
 * `Sequence strip OFF`) and an answer-excluded one starts OFF because the author said so,
 * and only the server knows which is which.
 */
export function initialIncluded(plan: WizardPlan): Record<string, boolean> {
  const state: Record<string, boolean> = {};
  for (const section of plan.sections) state[section.sectionId] = section.includedByDefault;
  return state;
}

/**
 * The section ids to EXCLUDE, given the toggle state.
 *
 * Only sections the plan itself included by default and the author then turned OFF.
 *
 * The `includedByDefault` guard is load-bearing, not defensive. A rule-hidden section starts
 * toggled off — that is what the plan says — and reading "off" alone as an author exclusion
 * would send every hidden section to the create route as one, which REMOVES it from the
 * definition. Hidden sections must ship inert instead: that is how they turn themselves on
 * when the type later declares what they bind. The first version of this function read the
 * toggle alone, and the wizard's own test caught it.
 *
 * An id the plan does not contain is never invented from the toggle map's keys: the server
 * refuses unknown ids (ENTITYVIEW-032) precisely because they mean the client planned against
 * a different body than the one it is instantiating.
 */
export function excludedSectionIds(plan: WizardPlan, included: Record<string, boolean>): string[] {
  return plan.sections
    .filter((section) => section.includedByDefault && included[section.sectionId] === false)
    .map((section) => section.sectionId);
}

/**
 * The ordering answer, trimmed to what the author actually MOVED.
 *
 * `PrioritiesStep` works on a full ordered list, and sending all of it made every section
 * a "priority": the whole plan landed in the named band (which suppressed the scanning
 * demotion), the explanation announced all six as leading the page, and a later base change
 * turned five of them into stale ids. The answer is the PREFIX that differs from the
 * archetype's own order — everything after the last moved item is not a preference.
 */
export function priorityPrefix(planOrder: readonly string[], ordered: readonly string[]): string[] {
  let lastMoved = -1;
  for (let index = 0; index < ordered.length; index += 1) {
    if (ordered[index] !== planOrder[index]) lastMoved = index;
  }
  return lastMoved < 0 ? [] : ordered.slice(0, lastMoved + 1);
}

/**
 * What the review step's Graph card should say, given the include toggles.
 *
 * The card read `plan.graphDefault.enabled` alone, which is the plan's answer BEFORE the
 * author's toggles: turning the launcher off left the card saying "enabled, default depth 2"
 * beside a draft the composer was about to ship with `graph.enabled: false`. The card and the
 * document have to answer the same question, and the composer's rule is the one that decides
 * — no surviving VISIBLE launcher means the block goes off (publish rule 015).
 */
export function graphSummaryKey(
  plan: WizardPlan,
  included: Record<string, boolean>
): 'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_ON' | 'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF' {
  if (plan.graphDefault.enabled === false) return 'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF';
  const hasLauncher = plan.sections.some(
    (section) =>
      section.component === 'graph-launcher' &&
      !section.hidden &&
      !section.excludedByAnswer &&
      included[section.sectionId] !== false
  );
  return hasLauncher
    ? 'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_ON'
    : 'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF';
}

/** How many sections the author is about to get, given their toggles. */
export function includedCount(plan: WizardPlan, included: Record<string, boolean>): number {
  return plan.sections.filter(
    (section) => !section.hidden && !section.excludedByAnswer && included[section.sectionId]
  ).length;
}

// The CTA

export interface CtaNote {
  /** The i18n key for the note beside the CTA. */
  key: string;
  /** The count it interpolates. */
  count: number;
}

/**
 * The note beside "Create draft & open editor".
 *
 * Counts the sections the author is ABOUT TO GET — visible and included — which is not the
 * number of plan rows. The mockup says "8 sections" beside a plan whose eighth row is
 * hidden and off; the spine's visible-section count wins (confessed mock artifact), because
 * the note is a promise about the page and a hidden row is not on the page.
 *
 * A plan that is not instantiable says so instead of counting: the CTA cannot run, and a
 * count beside a dead button reads as a page that is one click away.
 */
export function ctaNote(plan: WizardPlan, included: Record<string, boolean>): CtaNote {
  if (!plan.instantiable) {
    return { key: 'VIEW_BUILDER.WIZARD.CTA.NOT_INSTANTIABLE', count: 0 };
  }
  return { key: 'VIEW_BUILDER.WIZARD.CTA.NOTE', count: includedCount(plan, included) };
}

/**
 * What the CTA must SAY it cannot promise, beyond the count.
 *
 * Publish rules 024/025 are publish-only by design — a draft mid-composition legitimately
 * has nothing in it yet — so a wizard draft whose included set is all chrome is created
 * successfully and can never be published. That is the AC's "minimal types state
 * prerequisites for the publish gate", and it belongs beside the CTA rather than in a
 * refusal, because the draft is still worth creating: the author fixes it in the editor.
 *
 * `null` when there is nothing to warn about.
 */
export function publishPrerequisiteKey(
  plan: WizardPlan,
  included: Record<string, boolean>
): string | null {
  if (!plan.instantiable) return null;
  const kept = plan.sections.filter(
    (section) => !section.excludedByAnswer && !section.hidden && included[section.sectionId]
  );
  if (kept.length === 0) return null; // the CTA is already refused for this
  if (!kept.some((section) => section.isContent)) {
    return 'VIEW_BUILDER.WIZARD.CTA.NO_CONTENT_SECTION';
  }
  if (plan.headerUnbindable) return 'VIEW_BUILDER.WIZARD.CTA.TITLE_UNBOUND';
  return null;
}

/**
 * Why the CTA is disabled, or `null` when it can run.
 *
 * `create` permission is checked by the caller (the route gate); this is about the PLAN.
 * Two reasons, and they are different sentences: a plan needing values only a person can
 * supply is not the same as a plan whose author has turned everything off.
 */
export function ctaDisabledReason(
  plan: WizardPlan,
  included: Record<string, boolean>,
  options: CtaOptions = {}
): string | null {
  if (options.isPlanStale) return 'VIEW_BUILDER.WIZARD.CTA.PLAN_STALE';
  if (!plan.instantiable) return 'VIEW_BUILDER.WIZARD.CTA.NOT_INSTANTIABLE';
  if (includedCount(plan, included) === 0) return 'VIEW_BUILDER.WIZARD.CTA.NOTHING_INCLUDED';
  // The plan route computes `hasDraft` FOR THIS: creating over an existing draft is a 409
  // the author cannot read, and the resume dialog's own options are the remedy. Suppressed
  // when the author already chose discard-and-recreate, which is the choice that clears it.
  if (plan.hasDraft && !options.replaceExistingDraft) {
    return 'VIEW_BUILDER.WIZARD.CTA.DRAFT_EXISTS';
  }
  return null;
}

/** What the CALLER knows that the plan cannot: staleness, and the resume choice made. */
export interface CtaOptions {
  /**
   * The held plan no longer describes the current answers — a re-plan is in flight or
   * pending. Pressing Create then sends NEW answers with the OLD plan's exclusions, and
   * the server refuses ids the new base does not have (ENTITYVIEW-036).
   */
  isPlanStale?: boolean;
  /** The author chose discard-and-recreate on resume, so an existing draft is not a block. */
  replaceExistingDraft?: boolean;
}

// The AI path

/**
 * The answers to PLAN with, given the answers the author actually gave.
 *
 * `POST wizard/plan` has no plan for an `ai` starting point — it refuses it, deliberately,
 * because handing back a rules draft to a client that asked for AI would label one path as
 * the other. But the review step still needs a plan on the AI path, for two reasons that are
 * both about honesty rather than convenience:
 *
 * 1. **It is the FALLBACK.** The server guarantees the deterministic archetype draft when the
 *    model cannot produce something the gate accepts, and the archetype the server falls back
 *    to is exactly the one these substituted answers plan. So the review step is showing the
 *    author the floor they are guaranteed, not a different idea.
 * 2. **It carries `aiGenerationAvailable`.** The capability is a deployment posture the
 *    surface has to know before step 1 can decide whether to offer the path at all.
 *
 * The substitution is `template` with the SAME `kind`, which is what the server's own
 * `base_for_answers(..., ai_falls_back=True)` resolves to. Everything else is passed through:
 * a plan built from different priorities would be a preview of a draft nobody asked for.
 */
export function planAnswersFor(answers: WizardAnswers): WizardAnswers {
  if (answers.startingPoint !== 'ai') return answers;
  return { ...answers, startingPoint: 'template' };
}

/** Whether the AI path is the one the author chose AND the deployment can serve it. */
export function isGenerating(answers: WizardAnswers, plan: WizardPlan | null): boolean {
  return answers.startingPoint === 'ai' && plan?.aiGenerationAvailable === true;
}

/** How a generation outcome should be reported: as a success, or as an honest fallback. */
export type GenerationTone = 'success' | 'fallback';

export interface GenerationReport {
  /** The i18n key, without the `entities:` namespace. */
  key: string;
  tone: GenerationTone;
}

/**
 * What to TELL the author about a finished generation run.
 *
 * Six outcomes, six sentences, and the tone is derived from `usedModel` rather than from a
 * list of "good" outcomes — the server already decided which branch produced the document,
 * and a second opinion here could disagree with the record on the row.
 *
 * A fallback is `fallback`, not `error`. Nothing failed from the author's side: they have a
 * valid draft, composed by rules instead of by a model, and the sentence says which. Calling
 * it an error would ask them to retry something that already succeeded.
 */
export function generationReport(provenance: {
  outcome: string;
  usedModel: boolean;
}): GenerationReport {
  const known: Record<string, string> = {
    generated: 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.GENERATED',
    repaired: 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.REPAIRED',
    'fell-back-invalid': 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.FELL_BACK_INVALID',
    'fell-back-unparseable': 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.FELL_BACK_UNPARSEABLE',
    'model-unavailable': 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.MODEL_UNAVAILABLE',
    'stale-restart-exhausted': 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.STALE_RESTART',
  };
  return {
    // An outcome this build does not know about is reported as the generic fallback line
    // rather than as a missing translation key: a server that grew a seventh outcome must
    // not make an older surface print `VIEW_BUILDER.WIZARD...` at an author.
    key: known[provenance.outcome] ?? 'VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.UNKNOWN',
    tone: provenance.usedModel ? 'success' : 'fallback',
  };
}

// Resume

/**
 * What the surface may offer when the author returns to a type mid-wizard.
 *
 * `continue` is always available — saved answers can always be picked up. The other two
 * depend on a draft existing, and they are NOT the same action: opening the existing draft
 * abandons the wizard's remaining answers in favour of work already written, while
 * discard-and-recreate throws that draft away and rebuilds from the answers. Offering only
 * one of them is what makes a resume feel like a trap.
 */
export type ResumeOption = 'continue' | 'open-existing-draft' | 'discard-and-recreate';

export interface ResumeDecision {
  options: ResumeOption[];
  /** The step to land on. */
  step: WizardStep;
  /** The headline key for the resume prompt. */
  titleKey: string;
  /** The body key — it names WHY there is a choice at all. */
  bodyKey: string;
  /** The saved answers to resume with. */
  answers: WizardAnswers | null;
  /** The include toggles as they were saved, so a resume does not re-enable them. */
  excludeSections: string[];
}

/**
 * Map saved progress onto the resume choice.
 *
 * `null` progress is not a resume at all — a fresh wizard — and says so with its own keys
 * rather than an empty option list, because a prompt with no options is a dead end and a
 * caller that had to special-case `null` would decide the copy itself.
 */
export function resumeDecision(
  progress: WizardProgress | null,
  grants: ResumeGrants = {}
): ResumeDecision {
  if (progress === null) {
    return {
      options: ['continue'],
      step: FIRST_WIZARD_STEP,
      titleKey: 'VIEW_BUILDER.WIZARD.RESUME.FRESH_TITLE',
      bodyKey: 'VIEW_BUILDER.WIZARD.RESUME.FRESH_BODY',
      answers: null,
      excludeSections: [],
    };
  }
  if (!progress.hasDraft) {
    return {
      options: ['continue'],
      step: resumeStep(progress.step),
      titleKey: 'VIEW_BUILDER.WIZARD.RESUME.TITLE',
      bodyKey: 'VIEW_BUILDER.WIZARD.RESUME.BODY',
      answers: progress.answers,
      excludeSections: progress.excludeSections ?? [],
    };
  }
  return {
    options: [
      'open-existing-draft',
      // Offered only to a principal who can actually discard the draft. `DELETE
      // /entity-views/{id}/draft` gates on `entity-views:delete`, so offering it to a
      // create-only author would be an option that 403s — and the whole point of the
      // three-way choice is that each branch works.
      ...(grants.canDelete ? (['discard-and-recreate'] as const) : []),
      'continue',
    ],
    step: resumeStep(progress.step),
    titleKey: 'VIEW_BUILDER.WIZARD.RESUME.DRAFT_EXISTS_TITLE',
    bodyKey:
      progress.draftGenerationProvenance === 'wizard'
        ? 'VIEW_BUILDER.WIZARD.RESUME.DRAFT_FROM_WIZARD_BODY'
        : 'VIEW_BUILDER.WIZARD.RESUME.DRAFT_EXISTS_BODY',
    answers: progress.answers,
    excludeSections: progress.excludeSections ?? [],
  };
}

/** What the resume options depend on beyond the saved progress itself. */
export interface ResumeGrants {
  /** Whether the caller may discard the existing draft (`entity-views:delete`). */
  canDelete?: boolean;
}

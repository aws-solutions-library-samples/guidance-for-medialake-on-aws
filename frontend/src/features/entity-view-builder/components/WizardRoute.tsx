/**
 * The guided-creation wizard: five steps to a valid draft.
 *
 * ## Reachability is `flag AND create`, as TWO different refusals
 *
 * Same shape as `ViewsManagementRoute` and `ViewBuilderRoute` — a disabled feature and a
 * missing grant send an author to two different people. The permission here is `canCreate`
 * specifically, not `canAuthor`: an editor who may update and publish but not create has no
 * business in a surface whose only outcome is a new document, and the server agrees (all
 * five wizard routes gate on `entity-views:create`).
 *
 * ## The client asks; it never composes
 *
 * Every screen renders the PLAN the server returned, and the CTA sends ANSWERS plus the
 * include-toggle state. There is no local composition step. The determinism promise —
 * which the review step states out loud — is only true if the thing that composes the draft
 * is the thing that computed the plan.
 *
 * ## The plan is re-asked, not patched
 *
 * Changing an answer re-runs `POST /entity-views/wizard/plan`. Locally adjusting a held plan
 * would be a second implementation of the rules, and the first divergence between them would
 * show up as a draft that does not match the review step an author approved.
 *
 * ## "Save & finish later" is not a draft
 *
 * It writes the occ-protected WIZARD answers row. The whole point of the step is to leave
 * WITHOUT creating a draft — minting one to hold answers would produce exactly the empty
 * canvas the wizard exists to prevent, and would make an abandoned wizard indistinguishable from
 * abandoned work.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import {
  Button,
  Chip,
  Dialog,
  Radio,
  RadioGroup,
  Spinner,
  Switch,
  toast,
} from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { useEntityViewPermissions } from '@/authorization/hooks';
import {
  EMPTY_WIZARD_ANSWERS,
  firstServerFinding,
  useCreateWizardDraft,
  useDiscardWizardProgress,
  useGenerateWizardDraft,
  useSaveWizardProgress,
  useWizardPlan,
  useWizardProgress,
  type WizardAnswers,
  type WizardArchetype,
  type WizardPlan,
  type WizardStartingPoint,
} from '../api/wizard';
import {
  answerSummaries,
  archetypeLabelKey,
  excludedSectionIds,
  generationReport,
  isGenerating,
  planAnswersFor,
  priorityPrefix,
  initialIncluded,
  nextStep,
  previousStep,
  resumeDecision,
  startingPointLabelKey,
  stepIndex,
  stepLabelKey,
  stepState,
  WIZARD_STEPS,
  type ResumeOption,
  type WizardStep,
} from '../model/wizard';
import { WizardReviewStep } from './WizardReviewStep';

export interface WizardRouteProps {
  /** The type the wizard is bound to. */
  entityTypeId: string;
  /** Its display name, when the caller knows it. Falls back to the id. */
  displayName?: string;
  /**
   * Where the author came from, for the hand-off provenance line.
   *
   * `schema-builder` is the Schema Builder hand-off's entry; `clone` is the AC's
   * template-clone-with-guided-setup door (a row resolving to a platform seed). Absent =
   * they came from views management's plain create, which needs no provenance line — they
   * are already looking at the surface they came from.
   */
  handoff?: 'schema-builder' | 'clone';
  /** Land in the editor on the created draft. The route owns navigation. */
  onOpenEditor: (entityTypeId: string) => void;
  /** Leave without creating anything. */
  onExit: () => void;
}

/** The refusal surface, same shape the sibling routes use. */
function Refusal({ title, body }: { title: string; body: string }) {
  return (
    <div className="py-16 text-center" data-testid="wizard-refusal">
      <p className="text-lg font-medium text-[var(--color-text)]">{title}</p>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{body}</p>
    </div>
  );
}

export function WizardRoute(props: WizardRouteProps) {
  const { t } = useI18n(['entities', 'common']);
  const { canCreate } = useEntityViewPermissions();

  if (!canCreate) {
    return (
      <Refusal
        title={t('entities:VIEW_BUILDER.WIZARD.GATE.FORBIDDEN_TITLE')}
        body={t('entities:VIEW_BUILDER.WIZARD.GATE.FORBIDDEN_BODY')}
      />
    );
  }
  return <Wizard {...props} />;
}

function Wizard({ entityTypeId, displayName, handoff, onOpenEditor, onExit }: WizardRouteProps) {
  const { t } = useI18n(['entities', 'common']);
  // `canDelete` decides whether discard-and-recreate may be OFFERED at all: it deletes the
  // existing draft, which the server gates on `entity-views:delete`.
  const { canDelete } = useEntityViewPermissions();
  const [step, setStep] = useState<WizardStep>('start');
  const [answers, setAnswers] = useState<WizardAnswers>(EMPTY_WIZARD_ANSWERS);
  const [plan, setPlan] = useState<WizardPlan | null>(null);
  const [included, setIncluded] = useState<Record<string, boolean>>({});
  const [resumeOpen, setResumeOpen] = useState(false);
  const [resumeHandled, setResumeHandled] = useState(false);
  const [savedRevision, setSavedRevision] = useState<number | null>(null);
  // The author chose discard-and-recreate. Held rather than acted on: the existing draft is
  // only destroyed once they approve the plan at the CTA.
  const [replaceExistingDraft, setReplaceExistingDraft] = useState(false);
  // Include toggles restored from a saved row, applied to the first plan that arrives.
  const [restoredExclusions, setRestoredExclusions] = useState<string[]>([]);

  const progress = useWizardProgress(entityTypeId);
  const planner = useWizardPlan();
  const createDraft = useCreateWizardDraft();
  const generateDraft = useGenerateWizardDraft();
  const saveProgress = useSaveWizardProgress();
  const discardProgress = useDiscardWizardProgress();

  const label = displayName ?? entityTypeId;
  const decision = useMemo(
    () => resumeDecision(progress.data ?? null, { canDelete }),
    [progress.data, canDelete]
  );

  // Offer the resume choice ONCE, when the read lands and there is something to resume.
  // Guarded by `resumeHandled` rather than by the query's state: the query is refetched
  // after a save, and a prompt that reappeared then would interrupt the author mid-wizard
  // with a question about their own last action.
  if (!resumeHandled && !progress.isLoading && !progress.isError) {
    setResumeHandled(true);
    if (progress.data) {
      setSavedRevision(progress.data.revision);
      setResumeOpen(true);
    }
  }

  // Re-ask the server for the plan whenever the answers or the step that needs it change.
  // `planFor` is called imperatively rather than through a query key so that the request
  // and the state it lands in stay in one place — see the module note on not patching.
  const lastPlanned = useRef<string>('');
  const planFor = useCallback(
    (nextAnswers: WizardAnswers) => {
      // The AI path has no plan of its OWN — the server refuses one. It is planned as its
      // FALLBACK (`planAnswersFor`), which is the guaranteed archetype draft, so the
      // review step shows the floor rather than a different idea. The signature is keyed on
      // the SUBSTITUTED answers so that toggling `template` ⇄ `ai` does not re-request an
      // identical plan.
      const planned = planAnswersFor(nextAnswers);
      const signature = JSON.stringify(planned);
      lastPlanned.current = signature;
      planner.mutate(
        { entityTypeId, answers: planned },
        {
          onSuccess: (result) => {
            // A stale response must not overwrite a newer plan: the author can change an
            // answer while a plan is in flight, and the last request to RETURN is not
            // necessarily the last one SENT.
            if (lastPlanned.current !== signature) return;
            setPlan(result);
            setIncluded((previous) => mergeIncluded(result, previous, restoredExclusions));
            // Consumed once: after the first plan they are ordinary toggle state, and
            // re-applying them on every re-plan would fight the author's own changes.
            if (restoredExclusions.length > 0) setRestoredExclusions([]);
          },
        }
      );
    },
    // `planner` is a stable mutation object from react-query; including it would re-create
    // this callback on every mutation state change and re-fire the effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [entityTypeId, restoredExclusions]
  );

  // `start` is in here for ONE reason: `aiGenerationAvailable` rides on the plan, and step 1
  // has to know whether the AI path can be offered BEFORE the author picks it. Offering a
  // path guaranteed to fall back to the rules draft tells them something false about what
  // this platform can do (A4-5 applied to a capability rather than a permission). The cost is
  // one plan request on wizard open, which also warms the server's archetype-body memo that
  // step 3 would otherwise pay for.
  const needsPlan = step === 'start' || step === 'priorities' || step === 'review';
  // Whether the plan on screen was computed from the answers currently held. Compared on
  // the same signature the planner keys on — the SUBSTITUTED one — so the two cannot
  // disagree about "current", and switching to the AI path does not read as stale.
  const planSignature = JSON.stringify(planAnswersFor(answers));
  // The mutation remembers what it was last asked, which is what `lastPlanned` records.
  const isPlanCurrent =
    planner.variables !== undefined && JSON.stringify(planner.variables.answers) === planSignature;
  useEffect(() => {
    if (!needsPlan) return;
    if (lastPlanned.current === planSignature) return;
    planFor(answers);
  }, [answers, needsPlan, planFor, planSignature]);

  const update = (patch: Partial<WizardAnswers>) => {
    setAnswers((previous) => ({ ...previous, ...patch }));
  };

  const handleResume = (option: ResumeOption) => {
    setResumeOpen(false);
    if (option === 'open-existing-draft') {
      onOpenEditor(entityTypeId);
      return;
    }
    if (decision.answers) {
      setAnswers(decision.answers);
      setStep(decision.step);
    }
    // The saved include toggles come back with the answers. Without this, "Save & finish
    // later" from the review step silently re-enabled every section the author had turned
    // off — which is why the toggles are stored at all.
    setRestoredExclusions(decision.excludeSections);
    // `discard-and-recreate` is RECORDED here and acted on at the CTA. Destroying the draft
    // now — before the author has seen the plan — would take their work in exchange for a
    // plan they have not read; deferring it also makes the delete and the create ONE
    // decision instead of two, so a failed create cannot leave them with neither.
    setReplaceExistingDraft(option === 'discard-and-recreate');
  };

  const handleSaveAndFinishLater = () => {
    saveProgress.mutate(
      {
        entityTypeId,
        answers,
        revision: savedRevision,
        step,
        excludeSections: plan ? excludedSectionIds(plan, included) : restoredExclusions,
      },
      {
        onSuccess: (saved) => {
          setSavedRevision(saved.revision);
          toast.success(t('entities:VIEW_BUILDER.WIZARD.TOAST.SAVED'));
          onExit();
        },
        onError: () => toast.error(t('entities:VIEW_BUILDER.WIZARD.TOAST.SAVE_FAILED')),
      }
    );
  };

  const handleDiscard = () => {
    discardProgress.mutate(entityTypeId, {
      onSuccess: () => {
        toast.success(t('entities:VIEW_BUILDER.WIZARD.TOAST.DISCARDED'));
        onExit();
      },
      onError: () => toast.error(t('entities:VIEW_BUILDER.WIZARD.TOAST.DISCARD_FAILED')),
    });
  };

  const handleCreate = () => {
    if (!plan) return;
    createDraft.mutate(
      {
        entityTypeId,
        answers,
        excludeSections: excludedSectionIds(plan, included),
        replaceExistingDraft,
      },
      {
        onSuccess: () => {
          toast.success(t('entities:VIEW_BUILDER.WIZARD.TOAST.CREATED'));
          onOpenEditor(entityTypeId);
        },
        onError: (error) => {
          // The definition gate can refuse with a rule the author can act on. A generic "could
          // not be created" threw that away, while the route's docstring promised the
          // refusal "names the rule".
          const finding = firstServerFinding(error);
          toast.error(
            finding
              ? t('entities:VIEW_BUILDER.WIZARD.TOAST.CREATE_REFUSED', { finding })
              : t('entities:VIEW_BUILDER.WIZARD.TOAST.CREATE_FAILED')
          );
        },
      }
    );
  };

  const summaries = answerSummaries(answers);

  // Whether the CTA generates or composes. Reads the PLAN's capability, not a local guess:
  // an author who picked AI on a deployment that then lost its model alias must fall back to
  // the deterministic create rather than press a button that always fails over.
  const generating = isGenerating(answers, plan);

  const handleGenerate = () => {
    generateDraft.mutate(
      { entityTypeId, answers, replaceExistingDraft },
      {
        onSuccess: ({ generation }) => {
          // The outcome decides what to SAY, never whether it worked — every branch of the
          // server's loop returns a valid draft. A fallback reported as an error would ask
          // the author to retry something that already succeeded.
          const report = generationReport(generation);
          const message = t(`entities:${report.key}`);
          if (report.tone === 'success') toast.success(message);
          else toast.warning(message);
          onOpenEditor(entityTypeId);
        },
        onError: (error) => {
          // Reached only for the refusals BEFORE the loop — a missing grant, an existing
          // draft, a stale answer vocabulary. There is no "the model failed" error.
          const finding = firstServerFinding(error);
          toast.error(
            finding
              ? t('entities:VIEW_BUILDER.WIZARD.TOAST.CREATE_REFUSED', { finding })
              : t('entities:VIEW_BUILDER.WIZARD.GENERATE.FAILED')
          );
        },
      }
    );
  };

  // A FAILED progress read is not "nothing saved". The reader maps 404 to `null` precisely
  // so the two stay apart, and starting a fresh wizard on a 403 or a transport error would
  // hide the author's saved work and then overwrite it on the next save.
  if (progress.isError) {
    return (
      <div className="py-16 text-center" data-testid="wizard-progress-error">
        <p className="text-lg font-medium text-[var(--color-text)]">
          {t('entities:VIEW_BUILDER.WIZARD.RESUME.READ_FAILED_TITLE')}
        </p>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.RESUME.READ_FAILED_BODY')}
        </p>
        <Button size="sm" variant="ghost" onPress={() => progress.refetch()}>
          {t('entities:VIEW_BUILDER.GATE.RETRY')}
        </Button>
      </div>
    );
  }

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="EntityViewWizard" onReset={reset}>
          <div className="flex h-full flex-col" data-testid="wizard">
            {/* ── The wizard bar ──────────────────────────────────────────── */}
            <header className="flex flex-wrap items-center gap-3 border-b border-[var(--surface-border)] px-6 py-3">
              <h1 className="text-sm font-bold text-[var(--color-text)]">
                {t('entities:VIEW_BUILDER.WIZARD.TITLE')}
              </h1>
              <Chip size="sm" variant="warning">
                {label}
              </Chip>
              {/* The hand-off provenance. Absent when the author came from the surface
                  they can already see, because a line naming where they are is noise. */}
              {handoff ? (
                <span
                  className="text-xs text-[var(--color-text-secondary)]"
                  data-testid="wizard-handoff"
                >
                  {t(
                    handoff === 'schema-builder'
                      ? 'entities:VIEW_BUILDER.WIZARD.HANDOFF.SCHEMA_BUILDER'
                      : 'entities:VIEW_BUILDER.WIZARD.HANDOFF.CLONE'
                  )}
                </span>
              ) : null}
              <div className="ml-auto flex items-center gap-2">
                <Button
                  size="sm"
                  variant="ghost"
                  // Disabled until the progress read lands: saving before it does presents
                  // `revision: null`, which the server treats as create-on-absence and
                  // refuses with a 409 the author reads as "your work was not saved".
                  isDisabled={saveProgress.isPending || progress.isLoading}
                  onPress={handleSaveAndFinishLater}
                  data-testid="wizard-save-later"
                >
                  {t('entities:VIEW_BUILDER.WIZARD.SAVE_LATER')}
                </Button>
                <Button size="sm" variant="ghost" onPress={onExit}>
                  {t('entities:VIEW_BUILDER.WIZARD.CANCEL')}
                </Button>
              </div>
            </header>

            <div className="flex min-h-0 flex-1">
              {/* ── The stepper, with editable answer summaries ───────────── */}
              <nav
                className="w-64 shrink-0 overflow-y-auto border-r border-[var(--surface-border)] p-4"
                aria-label={t('entities:VIEW_BUILDER.WIZARD.STEPPER_ARIA')}
                data-testid="wizard-stepper"
              >
                <ol className="space-y-1">
                  {WIZARD_STEPS.map((candidate, index) => {
                    const state = stepState(candidate, step);
                    const summary = summaries.find((entry) => entry.step === candidate);
                    return (
                      <li
                        key={candidate}
                        className={
                          state === 'current'
                            ? 'rounded-lg border border-[var(--color-primary)] p-2'
                            : 'p-2'
                        }
                        aria-current={state === 'current' ? 'step' : undefined}
                      >
                        <div className="flex items-start gap-2">
                          <span className="mt-0.5 font-mono text-[10px] font-bold text-[var(--color-text-secondary)]">
                            {state === 'done' ? '✓' : index + 1}
                          </span>
                          <div className="min-w-0">
                            <p className="text-xs font-bold text-[var(--color-text)]">
                              {t(`entities:${stepLabelKey(candidate)}`)}
                            </p>
                            {summary ? (
                              <p className="mt-0.5 text-[11px] text-[var(--color-text-secondary)]">
                                {[
                                  ...summary.valueKeys.map((key) => t(`entities:${key}`)),
                                  ...summary.values,
                                ].join(' · ')}
                              </p>
                            ) : null}
                            {/* Every earlier answer stays editable from here — the mockup's
                                per-step Change affordance. A stepper whose answers are only
                                reachable by walking backwards makes an author redo three
                                screens to fix one. */}
                            {/* DONE only. Offering Change on a step ahead of the cursor let
                                an author jump forward past questions they had not answered,
                                landing on a review step built from defaults they never saw. */}
                            {summary && state === 'done' ? (
                              <Button
                                size="sm"
                                variant="ghost"
                                onPress={() => setStep(candidate)}
                                data-testid={`wizard-change-${candidate}`}
                              >
                                {t('entities:VIEW_BUILDER.WIZARD.CHANGE')}
                              </Button>
                            ) : null}
                          </div>
                        </div>
                      </li>
                    );
                  })}
                </ol>
              </nav>

              {/* ── The step body ────────────────────────────────────────── */}
              <div className="min-w-0 flex-1 overflow-y-auto p-6">
                {step === 'start' ? (
                  <StartStep
                    value={answers.startingPoint}
                    // `undefined` until the first plan lands, and `undefined` means NOT
                    // offered — an author must not be able to select the AI path in the
                    // window before the deployment's own answer has arrived.
                    aiAvailable={plan?.aiGenerationAvailable === true}
                    onChange={(value) => update({ startingPoint: value })}
                  />
                ) : null}
                {step === 'kind' ? (
                  <KindStep value={answers.kind} onChange={(value) => update({ kind: value })} />
                ) : null}
                {step === 'priorities' ? (
                  <PrioritiesStep
                    plan={plan}
                    isLoading={planner.isPending}
                    isError={planner.isError}
                    priorities={answers.priorities}
                    onChange={(priorities) => update({ priorities })}
                    planOrder={plan?.sections.map((section) => section.sectionId) ?? []}
                  />
                ) : null}
                {step === 'usage' ? (
                  <UsageStep scanning={answers.scanning} graph={answers.graph} onChange={update} />
                ) : null}
                {step === 'review' ? (
                  planner.isPending && plan === null ? (
                    <div className="flex justify-center py-24">
                      <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
                    </div>
                  ) : planner.isError || plan === null ? (
                    <div className="py-12" data-testid="wizard-plan-error">
                      <p className="text-sm text-danger">
                        {t('entities:VIEW_BUILDER.WIZARD.PLAN_FAILED')}
                      </p>
                      <Button size="sm" variant="ghost" onPress={() => planFor(answers)}>
                        {t('entities:VIEW_BUILDER.GATE.RETRY')}
                      </Button>
                    </div>
                  ) : (
                    <WizardReviewStep
                      plan={plan}
                      included={included}
                      onToggleSection={(sectionId, include) =>
                        setIncluded((previous) => ({ ...previous, [sectionId]: include }))
                      }
                      // Sets the STARTING POINT too. `base_for_answers` reads
                      // `startingPoint` first, so on a `blank` start setting `kind` alone
                      // left the selector a no-op that still reported `override: true` —
                      // the card then attributed a base to an author who had not picked it.
                      onChangeBase={(archetype: WizardArchetype) =>
                        update({ kind: archetype, startingPoint: 'template' })
                      }
                      onBack={() => setStep(previousStep(step))}
                      onCreate={generating ? handleGenerate : handleCreate}
                      isCreating={createDraft.isPending || generateDraft.isPending}
                      // `generate` swaps the CTA's label and adds the fallback promise. The
                      // include toggles stay on screen and stay meaningless to the model —
                      // they describe the FALLBACK plan, which is what the step is showing.
                      mode={generating ? 'generate' : 'compose'}
                      // The held plan does not describe these answers yet. Creating now
                      // would send NEW answers with the OLD plan's exclusions, which the
                      // server refuses (ENTITYVIEW-036).
                      isPlanStale={planner.isPending || !isPlanCurrent}
                      replaceExistingDraft={replaceExistingDraft}
                    />
                  )
                ) : null}

                {/* Forward navigation for the four answer steps. Review has its own CTA
                    row, so a Next here would be a second primary action on one screen. */}
                {step !== 'review' ? (
                  <div className="mt-6 flex items-center gap-2">
                    {stepIndex(step) > 0 ? (
                      <Button size="sm" variant="ghost" onPress={() => setStep(previousStep(step))}>
                        {t('entities:VIEW_BUILDER.WIZARD.BACK')}
                      </Button>
                    ) : null}
                    <Button
                      size="sm"
                      onPress={() => setStep(nextStep(step))}
                      data-testid="wizard-next"
                    >
                      {t('entities:VIEW_BUILDER.WIZARD.NEXT')}
                    </Button>
                  </div>
                ) : null}
              </div>
            </div>
          </div>

          {/* ── The resume choice ──────────────────────────────────────────── */}
          {resumeOpen ? (
            <Dialog
              isOpen
              onClose={() => setResumeOpen(false)}
              size="sm"
              aria-label={t(`entities:${decision.titleKey}`)}
            >
              <div data-testid="wizard-resume">
                <h2 className="text-base font-semibold text-[var(--color-text)]">
                  {t(`entities:${decision.titleKey}`)}
                </h2>
                <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                  {t(`entities:${decision.bodyKey}`, {
                    who: progress.data?.updatedBy ?? '',
                  })}
                </p>
                <div className="mt-4 flex flex-wrap gap-2">
                  {decision.options.map((option) => (
                    <Button
                      key={option}
                      size="sm"
                      variant={option === 'continue' ? 'primary' : 'ghost'}
                      onPress={() => handleResume(option)}
                      data-testid={`wizard-resume-${option}`}
                    >
                      {t(
                        `entities:VIEW_BUILDER.WIZARD.RESUME.${option.toUpperCase().replace(/-/g, '_')}`
                      )}
                    </Button>
                  ))}
                  <Button
                    size="sm"
                    variant="danger"
                    isDisabled={discardProgress.isPending}
                    onPress={handleDiscard}
                    data-testid="wizard-resume-discard"
                  >
                    {t('entities:VIEW_BUILDER.WIZARD.RESUME.DISCARD')}
                  </Button>
                </div>
              </div>
            </Dialog>
          ) : null}
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

/**
 * Carry the author's toggle decisions across a re-plan.
 *
 * A new plan may add, drop or re-order sections. A section the author already turned off
 * stays off; a NEW section takes the plan's own default. Resetting everything on each
 * re-plan would silently re-enable sections the author had declined, which is the kind of
 * quiet reversal that makes a wizard untrustworthy.
 */
function mergeIncluded(
  plan: WizardPlan,
  previous: Record<string, boolean>,
  restored: readonly string[] = []
): Record<string, boolean> {
  const next = initialIncluded(plan);
  for (const section of plan.sections) {
    const held = previous[section.sectionId];
    if (held !== undefined && !section.excludedByAnswer && !section.hidden) {
      next[section.sectionId] = held;
    }
  }
  // Exclusions restored from a saved row win over the plan's defaults on the first plan —
  // they are the author's own earlier decision, and they were saved so they would survive.
  for (const sectionId of restored) {
    if (sectionId in next) next[sectionId] = false;
  }
  return next;
}

// The four answer steps

const STARTING_POINTS: WizardStartingPoint[] = ['blank', 'template', 'ai'];

function StartStep({
  value,
  aiAvailable,
  onChange,
}: {
  value: WizardStartingPoint;
  /** Whether this deployment has a model seam the AI path can reach. */
  aiAvailable: boolean;
  onChange: (value: WizardStartingPoint) => void;
}) {
  const { t } = useI18n(['entities']);
  return (
    <div className="max-w-xl" data-testid="wizard-step-start">
      <h2 className="text-xl font-semibold text-[var(--color-text)]">
        {t('entities:VIEW_BUILDER.WIZARD.START.TITLE')}
      </h2>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
        {t('entities:VIEW_BUILDER.WIZARD.START.SUBTITLE')}
      </p>
      <RadioGroup
        className="mt-4"
        aria-label={t('entities:VIEW_BUILDER.WIZARD.START.TITLE')}
        value={value}
        onChange={(next) => onChange(next as WizardStartingPoint)}
      >
        {STARTING_POINTS.map((candidate) => (
          <Radio
            key={candidate}
            value={candidate}
            // The AI path is always VISIBLE — there are three paths, and hiding the third
            // would make the wizard look like it has two. It is SELECTABLE only where the
            // deployment configured a model: without one, every generation would fall back to
            // the rules draft, and offering it would be a promise this deployment cannot keep.
            isDisabled={candidate === 'ai' && !aiAvailable}
          >
            {t(`entities:${startingPointLabelKey(candidate)}`)}
            {candidate === 'ai' && !aiAvailable ? (
              <span
                className="ml-2 text-[10px] font-bold uppercase text-[var(--color-text-secondary)]"
                data-testid="wizard-ai-unconfigured"
              >
                {t('entities:VIEW_BUILDER.WIZARD.PATH.UNCONFIGURED_TAG')}
              </span>
            ) : null}
          </Radio>
        ))}
      </RadioGroup>
    </div>
  );
}

const KIND_OPTIONS: Array<WizardArchetype | 'rules'> = [
  'rules',
  'event',
  'media',
  'hierarchy',
  'custom',
];

function KindStep({
  value,
  onChange,
}: {
  value: WizardArchetype | null;
  onChange: (value: WizardArchetype | null) => void;
}) {
  const { t } = useI18n(['entities']);
  return (
    <div className="max-w-xl" data-testid="wizard-step-kind">
      <h2 className="text-xl font-semibold text-[var(--color-text)]">
        {t('entities:VIEW_BUILDER.WIZARD.KIND.TITLE')}
      </h2>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
        {t('entities:VIEW_BUILDER.WIZARD.KIND.SUBTITLE')}
      </p>
      <RadioGroup
        className="mt-4"
        aria-label={t('entities:VIEW_BUILDER.WIZARD.KIND.TITLE')}
        value={value ?? 'rules'}
        onChange={(next) => onChange(next === 'rules' ? null : (next as WizardArchetype))}
      >
        {KIND_OPTIONS.map((candidate) => (
          <Radio key={candidate} value={candidate}>
            {candidate === 'rules'
              ? t('entities:VIEW_BUILDER.WIZARD.ARCHETYPE.RULES_DECIDE')
              : t(`entities:${archetypeLabelKey(candidate)}`)}
          </Radio>
        ))}
      </RadioGroup>
    </div>
  );
}

function PrioritiesStep({
  plan,
  isLoading,
  isError,
  priorities,
  onChange,
  planOrder,
}: {
  plan: WizardPlan | null;
  isLoading: boolean;
  isError: boolean;
  priorities: string[];
  onChange: (priorities: string[]) => void;
  /** The plan's own section order — what "moved" is measured against. */
  planOrder: string[];
}) {
  const { t } = useI18n(['entities', 'common']);

  // Ordering is expressed with move-up/move-down rather than drag-and-drop. Not a
  // simplification: this list is short, and a keyboard-only author can reorder it — a
  // drag-only control would make an accessibility requirement out of a preference.
  const ordered = useMemo(() => {
    if (!plan) return [];
    const known = plan.sections.map((section) => section.sectionId);
    const named = priorities.filter((id) => known.includes(id));
    return [...named, ...known.filter((id) => !named.includes(id))];
  }, [plan, priorities]);

  const move = (index: number, delta: number) => {
    const next = [...ordered];
    const target = index + delta;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    // Only the PREFIX the author actually moved. Sending the whole list made every section
    // a stated priority: the explanation announced all of them as leading the page, the
    // scanning demotion was suppressed because nothing was left unnamed, and a later base
    // change turned the untouched tail into stale ids.
    onChange(priorityPrefix(planOrder, next));
  };

  if (isLoading && !plan) {
    return (
      <div className="flex justify-center py-24">
        <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
      </div>
    );
  }
  if (isError || !plan) {
    return (
      <p className="text-sm text-danger" data-testid="wizard-priorities-error">
        {t('entities:VIEW_BUILDER.WIZARD.PLAN_FAILED')}
      </p>
    );
  }

  return (
    <div className="max-w-xl" data-testid="wizard-step-priorities">
      <h2 className="text-xl font-semibold text-[var(--color-text)]">
        {t('entities:VIEW_BUILDER.WIZARD.PRIORITIES.TITLE')}
      </h2>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
        {t('entities:VIEW_BUILDER.WIZARD.PRIORITIES.SUBTITLE')}
      </p>
      <ol className="mt-4 divide-y divide-[var(--surface-border)] rounded-xl border border-[var(--surface-border)]">
        {ordered.map((sectionId, index) => (
          <li key={sectionId} className="flex items-center gap-2 px-3 py-2">
            <span className="font-mono text-[11px] text-[var(--color-text-secondary)]">
              {index + 1}
            </span>
            <span className="min-w-0 flex-1 text-sm text-[var(--color-text)]">{sectionId}</span>
            <Button
              size="sm"
              variant="ghost"
              isDisabled={index === 0}
              onPress={() => move(index, -1)}
              aria-label={t('entities:VIEW_BUILDER.WIZARD.PRIORITIES.MOVE_UP', {
                section: sectionId,
              })}
            >
              ↑
            </Button>
            <Button
              size="sm"
              variant="ghost"
              isDisabled={index === ordered.length - 1}
              onPress={() => move(index, 1)}
              aria-label={t('entities:VIEW_BUILDER.WIZARD.PRIORITIES.MOVE_DOWN', {
                section: sectionId,
              })}
            >
              ↓
            </Button>
          </li>
        ))}
      </ol>
    </div>
  );
}

function UsageStep({
  scanning,
  graph,
  onChange,
}: {
  scanning: boolean;
  graph: boolean;
  onChange: (patch: Partial<WizardAnswers>) => void;
}) {
  const { t } = useI18n(['entities']);
  return (
    <div className="max-w-xl space-y-4" data-testid="wizard-step-usage">
      <div>
        <h2 className="text-xl font-semibold text-[var(--color-text)]">
          {t('entities:VIEW_BUILDER.WIZARD.USAGE.TITLE')}
        </h2>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.USAGE.SUBTITLE')}
        </p>
      </div>
      <div className="space-y-3">
        <Switch isSelected={scanning} onChange={(value) => onChange({ scanning: value })}>
          {t('entities:VIEW_BUILDER.WIZARD.USAGE.SCANNING_LABEL')}
        </Switch>
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.USAGE.SCANNING_HELP')}
        </p>
        <Switch isSelected={graph} onChange={(value) => onChange({ graph: value })}>
          {t('entities:VIEW_BUILDER.WIZARD.USAGE.GRAPH_LABEL')}
        </Switch>
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.USAGE.GRAPH_HELP')}
        </p>
      </div>
    </div>
  );
}

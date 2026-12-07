/**
 * The wizard's review step: the explainable recommendation, before anything is written.
 *
 * Every claim on this screen comes from the PLAN the server returned. Nothing is derived
 * from what the surface happens to be rendering, because the screen's whole purpose is that
 * an author can trust it — the determinism promise is only worth stating if the thing
 * stating it and the thing composing the draft are the same answer.
 *
 * Four things this step is careful about:
 *
 * 1. **The recommendation card names the engine's conclusion AND the chosen base.** When
 *    they differ, it says so. The alternative-base selector is right there, so an author
 *    who overrides must be able to see that they did.
 * 2. **Every section row carries the signal that put it there** — and a rule-hidden row
 *    carries its hidden REASON instead, because the signal it lacks is not a signal.
 * 3. **The order is document order, and the copy says so.** Zone/column placement comes
 *    from the archetype and is untouched, so promising a top-to-bottom visual sequence
 *    would be a promise this step cannot keep.
 * 4. **The can't-bind note is the server's list, not a search for problems.** A type that
 *    binds everything gets no note at all.
 */

import { useI18n } from '@/i18n';
import { Button, Chip, Select, SelectItem, Switch } from '@/shared/components/ui/primitives';
import type { WizardArchetype, WizardPlan } from '../api/wizard';
import {
  archetypeLabelKey,
  cannotBindOutcomeKey,
  cannotBindReasonKey,
  componentLabelKey,
  ctaDisabledReason,
  ctaNote,
  publishPrerequisiteKey,
  excludedReasonKey,
  graphSummaryKey,
  sectionChip,
  signalLabelKey,
} from '../model/wizard';

const ARCHETYPE_OPTIONS: WizardArchetype[] = ['event', 'media', 'hierarchy', 'custom'];

export interface WizardReviewStepProps {
  plan: WizardPlan;
  /** Include-toggle state, keyed by section id. */
  included: Record<string, boolean>;
  onToggleSection: (sectionId: string, include: boolean) => void;
  /** Change the base the plan is built from (the alternative-base selector). */
  onChangeBase: (archetype: WizardArchetype) => void;
  onBack: () => void;
  onCreate: () => void;
  isCreating: boolean;
  /** Set when the caller's own gate refuses the CTA (permission, pending write). */
  createDisabledReason?: string | null;
  /** The held plan no longer matches the current answers — a re-plan is in flight. */
  isPlanStale?: boolean;
  /** The author chose discard-and-recreate, so an existing draft does not block the CTA. */
  replaceExistingDraft?: boolean;
  /**
   * Whether the CTA composes the plan on screen or asks a MODEL to compose.
   *
   * In `generate` mode the plan is still the honest thing to render: it is the FALLBACK the
   * server guarantees, so it is the floor the author is promised rather than a
   * preview of what the model will write — and the copy says exactly that. Rendering nothing
   * would leave the author approving an invisible document; rendering the plan and calling it
   * the model's output would be a claim about a document that does not exist yet.
   */
  mode?: 'compose' | 'generate';
}

export function WizardReviewStep({
  plan,
  included,
  onToggleSection,
  onChangeBase,
  onBack,
  onCreate,
  isCreating,
  createDisabledReason = null,
  isPlanStale = false,
  replaceExistingDraft = false,
  mode = 'compose',
}: WizardReviewStepProps) {
  const { t } = useI18n(['entities', 'common']);
  const note = ctaNote(plan, included);
  const disabledReason =
    createDisabledReason ??
    ctaDisabledReason(plan, included, { isPlanStale, replaceExistingDraft });
  const prerequisite = publishPrerequisiteKey(plan, included);
  const generating = mode === 'generate';

  return (
    <div className="max-w-4xl space-y-4" data-testid="wizard-review">
      <div>
        <h2 className="text-xl font-semibold text-[var(--color-text)]">
          {t('entities:VIEW_BUILDER.WIZARD.REVIEW.TITLE')}
        </h2>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.REVIEW.SUBTITLE', { type: plan.entityTypeId })}
        </p>
      </div>

      {/* ── The AI path's own promise, stated before the plan it is NOT ────── */}
      {generating ? (
        <section
          className="rounded-xl border border-dashed border-[var(--color-primary)] p-4"
          data-testid="wizard-generate-notice"
        >
          <p className="text-sm font-semibold text-[var(--color-text)]">
            {t('entities:VIEW_BUILDER.WIZARD.GENERATE.NOTICE_TITLE')}
          </p>
          {/* The one thing the author has to understand before pressing the button: what is
              below is the FALLBACK, not a preview of the model's answer. Saying it here rather
              than in a tooltip because a plan an author reads as "what I am about to get" is a
              plan they will believe was generated. */}
          <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.WIZARD.GENERATE.NOTICE_BODY')}
          </p>
          {/* And why the include switches below are off: the model composes the section list,
              and the generate request has no field to carry a toggle in. An enabled switch
              that changed nothing would be worse than a disabled one with a reason. */}
          <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.WIZARD.GENERATE.NOTICE_TOGGLES')}
          </p>
        </section>
      ) : null}

      {/* ── The archetype recommendation ──────────────────────────────────── */}
      <section
        className="rounded-xl border border-[var(--color-primary)] bg-[var(--color-primary-subtle,transparent)] p-4"
        data-testid="wizard-recommendation"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-[var(--color-text)]">
              {t('entities:VIEW_BUILDER.WIZARD.REVIEW.ARCHETYPE', {
                archetype: t(`entities:${archetypeLabelKey(plan.chosen.archetype)}`),
                base: plan.chosen.entryId,
                version: plan.chosen.version,
              })}
            </p>
            {/* The engine's conclusion, stated separately whenever the author overrode it.
                A card that showed only the chosen base would present the author's own
                choice back to them as the platform's recommendation. */}
            {plan.chosen.override ? (
              <p className="mt-1 text-xs text-[var(--status-warning-text)]">
                {t('entities:VIEW_BUILDER.WIZARD.REVIEW.OVERRIDE', {
                  recommended: t(`entities:${archetypeLabelKey(plan.recommendation.archetype)}`),
                })}
              </p>
            ) : null}
            <p className="mt-2 text-xs text-[var(--color-text-secondary)]">
              {t('entities:VIEW_BUILDER.WIZARD.REVIEW.DECIDING_SIGNALS')}
            </p>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {plan.recommendation.decidingSignals.map((signal) => (
                <Chip key={signal} size="sm" variant="success">
                  {t(`entities:${signalLabelKey(signal)}`)}
                </Chip>
              ))}
            </div>
            {/* Precedence, named. The ladder is ordered, and an author who can see WHY a
                lower rung lost can tell a recommendation from a guess. */}
            {plan.recommendation.rejected.length > 0 ? (
              <p className="mt-2 text-xs text-[var(--color-text-secondary)]">
                {t('entities:VIEW_BUILDER.WIZARD.REVIEW.PRECEDENCE', {
                  rejected: plan.recommendation.rejected.map((entry) => entry.archetype).join(', '),
                })}
              </p>
            ) : null}
          </div>
          <div className="shrink-0">
            <Select
              aria-label={t('entities:VIEW_BUILDER.WIZARD.REVIEW.BASE_SELECT_ARIA')}
              items={ARCHETYPE_OPTIONS.map((archetype) => ({ id: archetype }))}
              selectedKey={plan.chosen.archetype}
              onSelectionChange={(key) => onChangeBase(key as WizardArchetype)}
            >
              {(item) => (
                <SelectItem key={item.id} id={item.id}>
                  {t(`entities:${archetypeLabelKey(item.id)}`)}
                </SelectItem>
              )}
            </Select>
          </div>
        </div>
      </section>

      {/* ── The section plan, in document order ───────────────────────────── */}
      <section>
        <h3 className="text-[10px] font-bold uppercase tracking-[0.1em] text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.REVIEW.SECTIONS')}
        </h3>
        <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.WIZARD.REVIEW.SECTIONS_ORDER_NOTE')}
        </p>
        <ul
          className="mt-2 divide-y divide-[var(--surface-border)] rounded-xl border border-[var(--surface-border)]"
          data-testid="wizard-plan-sections"
        >
          {/* The header is a top-level block, not a section — it always ships and cannot be
              toggled, so it renders as a row without a switch rather than being left out of
              a list the author reads as "what my page will contain". */}
          <li className="flex items-center gap-3 px-3 py-2.5">
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-[var(--color-text)]">
                {t('entities:VIEW_BUILDER.WIZARD.REVIEW.HEADER_ROW')}
              </p>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {/* The BASE TEMPLATE's header, verbatim — not "the type's presentation
                    block", which is what this said while showing a binding nobody had
                    checked against the type. */}
                {t('entities:VIEW_BUILDER.WIZARD.REVIEW.HEADER_ROW_NOTE', {
                  title: String(plan.headerDefault.titleBinding ?? '—'),
                })}
              </p>
              {plan.headerUnbindable ? (
                <p
                  className="text-xs text-[var(--status-warning-text)]"
                  data-testid="wizard-header-unbindable"
                >
                  {t('entities:VIEW_BUILDER.WIZARD.REVIEW.HEADER_UNBINDABLE', {
                    field: plan.headerUnbindable,
                  })}
                </p>
              ) : null}
            </div>
            <Chip size="sm" variant="default">
              {t('entities:VIEW_BUILDER.WIZARD.REVIEW.ALWAYS')}
            </Chip>
          </li>

          {plan.sections.map((section) => {
            const chip = sectionChip(section);
            return (
              <li
                key={section.sectionId}
                className="flex items-center gap-3 px-3 py-2.5"
                data-testid={`wizard-section-${section.sectionId}`}
              >
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-semibold text-[var(--color-text)]">
                    {section.sectionId}
                    <span className="ml-2 text-[10px] font-bold uppercase tracking-wide text-[var(--color-text-secondary)]">
                      {t(`entities:${componentLabelKey(section.component)}`)}
                    </span>
                  </p>
                  {section.hidden ? (
                    <p className="text-xs text-[var(--status-warning-text)]">
                      {t('entities:VIEW_BUILDER.WIZARD.REVIEW.HIDDEN_NOTE')}{' '}
                      {t('entities:VIEW_BUILDER.WIZARD.REVIEW.HIDDEN_LOCKED')}
                    </p>
                  ) : null}
                  {section.excludedByAnswer ? (
                    <p className="text-xs text-[var(--color-text-secondary)]">
                      {t(`entities:${excludedReasonKey(section)}`)}{' '}
                      {t('entities:VIEW_BUILDER.WIZARD.REVIEW.EXCLUDED_LOCKED')}
                    </p>
                  ) : null}
                  {section.reboundBinding ? (
                    <p className="text-xs text-[var(--color-text-secondary)]">
                      {t('entities:VIEW_BUILDER.WIZARD.REVIEW.REBOUND', {
                        binding: section.reboundBinding,
                      })}
                    </p>
                  ) : null}
                  {section.droppedBinding ? (
                    <p className="text-xs text-[var(--status-warning-text)]">
                      {t('entities:VIEW_BUILDER.WIZARD.REVIEW.DROPPED', {
                        binding: section.droppedBinding,
                      })}
                    </p>
                  ) : null}
                </div>
                <Chip size="sm" variant={chip.variant === 'warning' ? 'warning' : 'success'}>
                  {t(`entities:${chip.labelKey}`)}
                </Chip>
                {/* DISABLED where it would do nothing. A rule-hidden row must ship inert so
                    it self-enables later, and an answer-excluded row is dropped whatever the
                    toggle says — so both switches used to move while the draft ignored them.
                    A control that changes nothing is the dead affordance this feature's
                    affordance model exists to stop.

                    And in GENERATE mode all of them are that: the model composes the
                    document, and `POST wizard/generate` has no `excludeSections` field to
                    send them in. Leaving them live would have let an author turn six sections
                    off and receive a draft containing all six — with the notice above
                    promising this plan was what they would get. */}
                <Switch
                  isSelected={included[section.sectionId] ?? section.includedByDefault}
                  isDisabled={generating || section.hidden || section.excludedByAnswer}
                  onChange={(value) => onToggleSection(section.sectionId, value)}
                  aria-label={t('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA', {
                    section: section.sectionId,
                  })}
                />
              </li>
            );
          })}
        </ul>
      </section>

      {/* ── Also configured ──────────────────────────────────────────────── */}
      <section className="grid gap-3 sm:grid-cols-2" data-testid="wizard-also-configured">
        <div className="rounded-xl border border-[var(--surface-border)] p-3">
          <h4 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.WIZARD.REVIEW.PROFILES')}
          </h4>
          {Object.keys(plan.relationshipProfiles).length === 0 ? (
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {t('entities:VIEW_BUILDER.WIZARD.REVIEW.NO_PROFILES')}
            </p>
          ) : (
            <ul className="mt-1 space-y-1">
              {Object.entries(plan.relationshipProfiles).map(([sectionId, relationshipType]) => (
                <li key={sectionId} className="text-xs text-[var(--color-text)]">
                  <span className="font-semibold">{sectionId}</span>
                  <span className="text-[var(--color-text-secondary)]"> · {relationshipType}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="rounded-xl border border-[var(--surface-border)] p-3">
          <h4 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.WIZARD.REVIEW.GRAPH')}
          </h4>
          <p className="mt-1 text-xs text-[var(--color-text)]" data-testid="wizard-graph-card">
            {/* Reads the TOGGLES too: turning the launcher off ships the block disabled
                (publish rule 015), and a card that only read the plan's own answer said
                "enabled" beside a draft that was about to say otherwise. */}
            {graphSummaryKey(plan, included) === 'VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF'
              ? t('entities:VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF')
              : t('entities:VIEW_BUILDER.WIZARD.REVIEW.GRAPH_ON', {
                  depth: String(plan.graphDefault.defaultDepth ?? '—'),
                })}
          </p>
        </div>
      </section>

      {/* ── Why this plan, the determinism line, and the honest can't-bind note ── */}
      <section
        className="rounded-xl border border-dashed border-[var(--surface-border)] p-4"
        data-testid="wizard-explanation"
      >
        <p className="text-sm text-[var(--color-text)]">
          <span className="font-semibold">{t('entities:VIEW_BUILDER.WIZARD.REVIEW.WHY')} </span>
          {/* The server's own assembled paragraph — including the determinism sentence. It
              is not re-worded here: a client that paraphrased it would be a second author
              of the explanation, free to describe a plan it did not compute. */}
          {plan.explanation}
        </p>
        {plan.cannotBind.length > 0 ? (
          <div className="mt-3" data-testid="wizard-cannot-bind">
            <h4 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--status-warning-text)]">
              {t('entities:VIEW_BUILDER.WIZARD.REVIEW.CANNOT_BIND')}
            </h4>
            <ul className="mt-1 space-y-1">
              {plan.cannotBind.map((row) => (
                <li key={row.sectionId} className="text-xs text-[var(--color-text-secondary)]">
                  <span className="font-semibold text-[var(--color-text)]">{row.sectionId}</span>
                  {' — '}
                  {t(`entities:${cannotBindReasonKey(row)}`)}
                  {' · '}
                  {t(`entities:${cannotBindOutcomeKey(row)}`)}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {plan.unresolvedPlaceholders.length > 0 ? (
          <p className="mt-3 text-xs text-[var(--status-warning-text)]">
            {t('entities:VIEW_BUILDER.WIZARD.REVIEW.UNRESOLVED', {
              placeholders: plan.unresolvedPlaceholders.join(', '),
            })}
          </p>
        ) : null}
        {plan.stalePriorities.length > 0 ? (
          <p className="mt-2 text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.WIZARD.REVIEW.STALE_PRIORITIES', {
              sections: plan.stalePriorities.join(', '),
            })}
          </p>
        ) : null}
      </section>

      {/* ── The CTA ──────────────────────────────────────────────────────── */}
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="ghost" onPress={onBack}>
          {t('entities:VIEW_BUILDER.WIZARD.BACK')}
        </Button>
        <span className="text-xs text-[var(--color-text-secondary)]" data-testid="wizard-cta-note">
          {t(`entities:${note.key}`, { count: note.count })}
        </span>
        <div className="ml-auto">
          <Button
            size="md"
            isDisabled={disabledReason !== null || isCreating}
            onPress={onCreate}
            aria-describedby={disabledReason ? 'wizard-cta-reason' : undefined}
            data-testid={generating ? 'wizard-generate' : 'wizard-create'}
          >
            {t(
              generating
                ? 'entities:VIEW_BUILDER.WIZARD.GENERATE.CTA'
                : 'entities:VIEW_BUILDER.WIZARD.CREATE'
            )}
          </Button>
        </div>
      </div>
      {disabledReason ? (
        <p className="text-xs text-[var(--status-warning-text)]">
          <span id="wizard-cta-reason">{t(`entities:${disabledReason}`)}</span>
        </p>
      ) : null}
      {/* The publish gate's prerequisites, stated where the author still has the plan in
          front of them. Rules 024/025 are publish-only, so this draft WILL be created and
          then cannot be published — which is worth a sentence, not a refusal. */}
      {prerequisite ? (
        <p
          className="text-xs text-[var(--status-warning-text)]"
          data-testid="wizard-publish-prerequisite"
        >
          {t(`entities:${prerequisite}`)}
        </p>
      ) : null}
    </div>
  );
}

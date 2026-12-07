/**
 * The entity view builder.
 *
 * The public surface is the route component; everything else is internal to the feature.
 * The model modules are exported because the wizard composes definitions
 * with the same operations, and a second copy of the grouping invariant is the last
 * thing this feature needs.
 */

export { ViewBuilderRoute } from './components/ViewBuilderRoute';
export type { ViewBuilderRouteProps } from './components/ViewBuilderRoute';
export {
  MAX_SECTIONS,
  RECOMMENDED_SECTIONS,
  budgetState,
  budgetTier,
  formatPayload,
  visibleSectionCount,
} from './model/budget';
export type { BudgetState, BudgetTier } from './model/budget';
export {
  OVERVIEW_GROUP_ID,
  addSection,
  createGroup,
  deleteGroup,
  deleteSection,
  duplicateSection,
  isGrouped,
  isVisible,
  moveGroup,
  moveSection,
  moveSectionBefore,
  nudgeSection,
  restoreSection,
  sectionById,
  sectionsOf,
  setGroupLabel,
  setSectionGroup,
  setSectionLabel,
  setSectionRail,
  setSectionSpan,
  setSectionVisible,
  setSectionZone,
} from './model/composition';
export type { RemovedSection } from './model/composition';
export { dropSlotId, parseDropSlot, resolveDropSlot } from './model/dropTargets';
export type { DropSlot, ResolvedDrop } from './model/dropTargets';
export { LIBRARY_ITEMS } from './model/libraryItems';
export type { LibraryItem } from './model/libraryItems';
export { NO_FINDINGS, anchorForPath, readFindings, reanchorFindings } from './model/findings';
export type { AnchoredFinding, FindingsReport, ServerFinding } from './model/findings';
export { useCreateDraft, usePublishDraft, useSaveDraft, useViewRecord } from './api/drafts';
export type { ViewDraftDetail, ViewRecord } from './api/drafts';

export { ViewsManagementRoute } from './components/ViewsManagementRoute';
export type { ViewsManagementRouteProps } from './components/ViewsManagementRoute';
export { useArchiveView, useRollbackView, useViewsOverview } from './api/overview';
export type {
  ConsumersSee,
  GenerationProvenance,
  SourceUpdateAvailability,
  ViewFlag,
  ViewFlagKind,
  ViewFlagSeverity,
  ViewLifecycleStatus,
  ViewOverviewItem,
} from './api/overview';
export { useViewVersions } from './api/versions';
export type { ViewVersionEntry } from './api/versions';

// ── Template drift: currency, diff, re-adopt ─────────────────────
// The section is exported for the panel's own composition and for the wizard's
// template-clone path, which asks the same question about a fresh import.
export { TemplateDriftSection } from './components/TemplateDriftSection';
export type { TemplateDriftSectionProps } from './components/TemplateDriftSection';
export { useTemplateDiff } from './api/templateDiff';
export type {
  DiffComparand,
  DiffEntryChange,
  DiffEntryKind,
  ReAdoptDecision,
  ReAdoptReasonKey,
  SourceCurrencyDetail,
  TemplateDiff,
  TemplateDiffEntry,
  TemplateDiffResponse,
} from './api/templateDiff';
export {
  VIEWS_FILTERS,
  filterCounts,
  matchesFilter,
  rowAffordances,
  summarize,
} from './model/viewsList';
export type { RowAffordances, ViewsFilter, ViewsSummary } from './model/viewsList';

// ── The guided-creation wizard ───────────────────────────────────
// The model is exported alongside the route because the Schema Builder hand-off
// needs the same resume decision and the same step vocabulary to describe where it is
// sending the author — a second copy of either would be a second answer to "what does
// resume offer".
export { WizardRoute } from './components/WizardRoute';
export type { WizardRouteProps } from './components/WizardRoute';
export { WizardReviewStep } from './components/WizardReviewStep';
export type { WizardReviewStepProps } from './components/WizardReviewStep';
export {
  EMPTY_WIZARD_ANSWERS,
  useCreateWizardDraft,
  useDiscardWizardProgress,
  useSaveWizardProgress,
  useWizardPlan,
  useWizardProgress,
  wizardKeys,
} from './api/wizard';
export type {
  WizardAnswers,
  WizardArchetype,
  WizardCannotBind,
  WizardChosenBase,
  WizardPlan,
  WizardPlanSection,
  WizardProgress,
  WizardRecommendation,
  WizardStartingPoint,
} from './api/wizard';
export {
  FIRST_WIZARD_STEP,
  REVIEW_WIZARD_STEP,
  WIZARD_STEPS,
  answerSummaries,
  ctaDisabledReason,
  ctaNote,
  excludedSectionIds,
  includedCount,
  initialIncluded,
  nextStep,
  previousStep,
  resumeDecision,
  resumeStep,
  sectionChip,
  stepIndex,
  stepState,
} from './model/wizard';
export type {
  AnswerSummary,
  CtaNote,
  ResumeDecision,
  ResumeOption,
  SignalChip,
  StepState,
  WizardStep,
} from './model/wizard';
export { wizardChip } from './model/viewsList';
export type { WizardChip } from './model/viewsList';

// ── The Schema Builder hand-off ──────────────────────────────────
// The offer component is the ONE thing schema-builder imports from this feature: every fact
// it needs — the `entity-views:create` grant, whether the type already has a view, where the
// wizard lives — is this feature's, and a copy on the other side of the app goes stale.
export { ViewHandoffOffer } from './components/ViewHandoffOffer';
export type { ViewHandoffOfferProps } from './components/ViewHandoffOffer';
export { handoffActionLabelKey, handoffOffer, supersedeCheck } from './model/handoff';
export { declineHandoff, handoffDeclined, resetHandoffDeclines } from './model/handoffDecline';
export type {
  DraftProvenance,
  HandoffAction,
  HandoffGrants,
  HandoffKind,
  HandoffOffer,
  SupersedeCheck,
} from './model/handoff';
export { GenerationProvenancePanel } from './components/GenerationProvenancePanel';
export { RebuildSection } from './components/RebuildSection';
export {
  rebuildKeys,
  useAcceptRebuild,
  useCreateRebuild,
  useDiscardRebuild,
  useRebuildCandidate,
  type RebuildCandidate,
  type RebuildComparand,
  type RebuildSource,
} from './api/rebuild';

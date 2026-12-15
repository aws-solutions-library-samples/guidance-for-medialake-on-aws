/**
 * ExecutionDetail — Shows execution metadata, error details, and step timeline.
 *
 * Simplified V1.0 implementation with basic step display.
 */

import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { clsx } from 'clsx';
import { ArrowLeft, ArrowUpRight, ChevronRight, GitBranch, Network, X } from 'lucide-react';
import { Surface, Badge, Button, Spinner, Switch } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { formatElapsed } from '@/shared/utils/format';
import {
  useBranchesTaken,
  useExecution,
  useExecutionSnapshot,
  useExecutionTimeline,
} from '../api/executions';
import { useAssetTitles } from '@/features/entities/api/assetTitles';
import { ExecutionStatusBadge } from './ExecutionStatusBadge';
import { StepTimeline, type TimelineFocus } from './StepTimeline';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import { ExecutionCostPanel } from './ExecutionCostPanel';
import { StepErrorDisplay } from './StepErrorDisplay';
import { ExecutionErrorMessage } from './ExecutionErrorMessage';
import { StepInspectorPanel } from './StepInspectorPanel';
import { InvolvedAssets, type AssetRef } from './InvolvedAssets';
import { childExecutionIdForStep } from './executionDetailModel';
import {
  branchLabelFor,
  countInternalSteps,
  formatRunTimestamp,
  rootFailedStep,
  stepMetaFromConfiguration,
  visibleSteps,
} from './runStepModel';
import type { TimelineEntry } from '../types';

/** Step statuses that surface failure legibility (error class + logs). */
const FAILED_STEP_STATUSES = new Set(['failed', 'timed_out']);

/** Terminal statuses — a non-terminal execution polls its timeline live. */
const TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'timed_out', 'aborted']);

// Component

/**
 * One content component, two containers:
 * - `route`  → two-column layout (summary + assets aside | timeline main),
 *   used by the deep-link route `/workflows/executions/{id}`.
 * - `drawer` → single-column, used inside the in-context SidePanel drawer.
 * Both render the SAME content; only the column layout differs.
 */
export type ExecutionDetailLayout = 'route' | 'drawer';

interface ExecutionDetailProps {
  executionId: string;
  layout?: ExecutionDetailLayout;
  /** When true, render a muted "archived, read-only" note (cold-tier run). */
  readOnly?: boolean;
  /**
   * Deep link: scroll-anchor this step in the timeline and open its inspector.
   * Sharing "look at this step" is the whole point — a link that only opens the
   * run leaves the recipient hunting for the step the sender meant.
   */
  stepName?: string;
  /** Deep link: which inspector tab to open on that step. */
  tab?: string;
  /**
   * The asset the HOST surface is already about, when there is one.
   *
   * Set by the asset-detail Pipelines tab, whose drawer is opened from a run
   * card whose own produced list is what this view calls "Registered in
   * catalog" — the same four rows the reader just clicked, with this asset's id
   * repeated on every one of them. When set, that section drops the redundant
   * asset link and starts collapsed, because it is the thing the reader came
   * FROM rather than something they came to discover.
   *
   * Unset on the `/workflows/executions/{id}` route, where the run is the
   * subject and its registrations are the point.
   */
  scopedAssetId?: string;
  /**
   * Close the panel hosting this view. When given, the header carries a close
   * button — a drawer could otherwise only be left with Escape or a click on the
   * backdrop, neither of which is visible on the screen.
   */
  onClose?: () => void;
}

export function ExecutionDetail({
  executionId,
  layout = 'drawer',
  readOnly = false,
  stepName,
  tab,
  scopedAssetId,
  onClose,
}: ExecutionDetailProps) {
  // Composition drill-through: walking into a child execution
  // pushes onto this stack; the breadcrumb pops back to the parent. The child
  // view is this same component — the existing execution UI, unmodified.
  const [drillStack, setDrillStack] = useState<string[]>([]);
  const activeExecutionId = drillStack[drillStack.length - 1] ?? executionId;

  return (
    <ExecutionDetailView
      key={activeExecutionId}
      executionId={activeExecutionId}
      layout={layout}
      readOnly={readOnly}
      // The deep-linked step belongs to the ROOT execution only. Drilling into a
      // child run must not re-open a step name that happens to collide there.
      stepName={drillStack.length > 0 ? undefined : stepName}
      tab={drillStack.length > 0 ? undefined : tab}
      // NOT carried into a child run. The host asset scopes the run the reader
      // opened; a child execution may register artifacts on entirely different
      // assets, and hiding their ids there would leave unlabelled rows.
      scopedAssetId={drillStack.length > 0 ? undefined : scopedAssetId}
      onClose={onClose}
      isChildView={drillStack.length > 0}
      onDrillIn={(childId) => setDrillStack((s) => [...s, childId])}
      onDrillBack={() => setDrillStack((s) => s.slice(0, -1))}
    />
  );
}

interface ExecutionDetailViewProps extends ExecutionDetailProps {
  isChildView: boolean;
  onDrillIn: (childExecutionId: string) => void;
  onDrillBack: () => void;
}

function ExecutionDetailView({
  executionId,
  layout = 'drawer',
  readOnly = false,
  stepName,
  tab,
  scopedAssetId,
  onClose,
  isChildView,
  onDrillIn,
  onDrillBack,
}: ExecutionDetailViewProps) {
  const { t } = useI18n(['workflows', 'common']);
  const { canViewCosts } = usePipelinePermissions();
  const { data: execution, isLoading } = useExecution(executionId);
  // Poll the timeline while the run may still be in-flight; stop once terminal.
  const isLive = !!execution && !TERMINAL_STATUSES.has(execution.status);
  const { data: timeline, isLoading: timelineLoading } = useExecutionTimeline(executionId, isLive);
  // The as-ran definition: it is what names a step the way the canvas does (the
  // node's label rather than its alias) and says which steps are conditional.
  const { data: snapshot } = useExecutionSnapshot(executionId);
  const stepMeta = useMemo(
    () => stepMetaFromConfiguration(snapshot?.configuration),
    [snapshot?.configuration]
  );
  // Compiler plumbing (choice, join and error-handler states) is recorded like any
  // other state. Hidden until asked for: it doubled the list without saying
  // anything the authored steps do not.
  const [showInternal, setShowInternal] = useState(false);
  const internalCount = useMemo(() => countInternalSteps(timeline ?? []), [timeline]);
  const branchStepNames = useMemo(
    () =>
      (timeline ?? [])
        .filter((step) => (stepMeta.get(step.stepName)?.branches.length ?? 0) > 0)
        .map((step) => step.stepName),
    [timeline, stepMeta]
  );
  const branchesTaken = useBranchesTaken(execution?.pipelineId, executionId, branchStepNames);
  const listedSteps = useMemo(
    () =>
      visibleSteps(timeline ?? [], showInternal).map((step) => {
        const handle = branchesTaken.get(step.stepName);
        if (!handle || step.branchTaken) return step;
        return { ...step, branchTaken: branchLabelFor(stepMeta.get(step.stepName), handle) };
      }),
    [timeline, showInternal, branchesTaken, stepMeta]
  );
  // The file this run worked on. New runs carry its name; for an older run the
  // input asset's title is read once, so the panel never shows only an id.
  const inputAssetId = execution?.inputSubjects?.[0]?.assetId ?? execution?.involvedAssets?.[0];
  const assetTitles = useAssetTitles(
    execution && !execution.subjectName && inputAssetId ? [inputAssetId] : []
  );
  const fileName = execution?.subjectName ?? (inputAssetId ? assetTitles[inputAssetId] : undefined);
  // A step the reader followed an Upstream link to: revealed, scrolled to and
  // opened. The nonce lets the same step be asked for twice.
  const [focus, setFocus] = useState<TimelineFocus | null>(null);
  // Every step a link has landed on, with the nonce of its last landing. It
  // keys that step's panel, so the panel opens on arrival and then STAYS as the
  // reader left it when they follow another link onward.
  const [landedOn, setLandedOn] = useState<Record<string, number>>({});
  const goToStep = (name: string) => {
    const nonce = (focus?.nonce ?? 0) + 1;
    setFocus({ stepName: name, nonce });
    setLandedOn((previous) => ({ ...previous, [name]: nonce }));
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-16">
        <Spinner size="lg" />
      </div>
    );
  }

  if (!execution) {
    return null;
  }

  const hasFailed = execution.status === 'failed' || execution.status === 'timed_out';
  // The step the run failed at, and that step's own error. The run-level message
  // is the state machine's ("Node 'x' failed during execution."), which names the
  // step but never the reason.
  const failedStep = hasFailed
    ? rootFailedStep(timeline ?? [], execution.failedStateName)
    : undefined;
  const failedStepLabel = failedStep
    ? (stepMeta.get(failedStep.stepName)?.label ?? failedStep.stepName)
    : undefined;

  // Involved assets: inputs (identity only) + catalog registrations. Fall
  // back to the flat involved-asset ids as inputs when the structured refs are
  // absent. Produced refs pass through WHOLE — narrowing them here is what
  // previously kept their labels, versions and components off the screen.
  const toInputRefs = (
    refs: Array<{ assetId: string; representationId?: string }> | undefined
  ): AssetRef[] =>
    (refs ?? []).map((r) => ({ assetId: r.assetId, representationId: r.representationId }));
  const inputRefs = toInputRefs(execution.inputSubjects);
  const producedRefs = execution.producedAssets ?? [];
  const inputFallback: AssetRef[] =
    inputRefs.length === 0 && producedRefs.length === 0
      ? (execution.involvedAssets ?? []).map((assetId) => ({ assetId }))
      : [];
  const hasAnyAsset = inputRefs.length > 0 || producedRefs.length > 0 || inputFallback.length > 0;
  // A running/in-flight run may not have settled its produced set yet.
  const producedResolving = !TERMINAL_STATUSES.has(execution.status);

  // Two-column on the route; single column in the drawer (same content).
  const containerClass =
    layout === 'route'
      ? 'grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(260px,1fr)]'
      : 'space-y-4';

  return (
    <div className={containerClass} data-testid="execution-detail" data-layout={layout}>
      {readOnly && (
        <div
          className="rounded-md border border-dashed border-border bg-surface px-3 py-2 text-xs text-text-secondary lg:col-span-2"
          role="note"
        >
          {t('PIPELINES.EXECUTIONS.DETAIL.ARCHIVED_READONLY')}
        </div>
      )}
      {/* Composition drill-through breadcrumb: back to the parent. */}
      {isChildView && (
        <div className="lg:col-span-2">
          <button
            type="button"
            onClick={onDrillBack}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-bg-hover hover:text-text"
          >
            <ArrowLeft size={13} aria-hidden="true" />
            {t('PIPELINES.EXECUTIONS.DETAIL.BACK_TO_PARENT')}
          </button>
        </div>
      )}
      {/* A spawned child names its parent even on a direct deep link. */}
      {!isChildView && execution.parentExecutionId && (
        <div
          className="rounded-md border border-border bg-surface px-3 py-2 text-xs text-text-secondary lg:col-span-2"
          role="note"
        >
          {t('PIPELINES.EXECUTIONS.DETAIL.SPAWNED_BY_PARENT', {
            parentExecutionId: execution.parentExecutionId,
          })}
        </div>
      )}
      <div className="space-y-4">
        {/* Header */}
        <Surface variant="card">
          <Surface.Header>
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-lg font-semibold text-text">
                {t('PIPELINES.EXECUTIONS.DETAIL.TITLE')}
              </h2>
              <div className="flex items-center gap-2">
                {/* The run chain this run belongs to — every run its correlation id
                    ties together, with the edges that actually started them. */}
                {execution.correlationId && (
                  <Link
                    to="/workflows/correlations/$correlationId"
                    params={{ correlationId: execution.correlationId }}
                    search={{ executionId: execution.executionId }}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-bg-hover hover:text-text"
                    data-testid="execution-view-story"
                  >
                    <Network size={13} aria-hidden="true" />
                    {t('PIPELINES.EXECUTIONS.DETAIL.VIEW_STORY')}
                  </Link>
                )}
                {/* View this run on the canvas (read-only as-ran replay). */}
                <Link
                  to="/workflows/canvas/$pipelineId"
                  params={{ pipelineId: execution.pipelineId }}
                  search={{ executionId: execution.executionId, live: isLive }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-bg-hover hover:text-text"
                >
                  <GitBranch size={13} aria-hidden="true" />
                  {t('PIPELINES.EXECUTIONS.DETAIL.VIEW_ON_CANVAS')}
                </Link>
                <ExecutionStatusBadge status={execution.status} />
                {onClose && (
                  <Button
                    variant="ghost"
                    size="sm"
                    isIconOnly
                    onPress={onClose}
                    aria-label={t('common:ACCESSIBILITY.CLOSE_PANEL')}
                    data-testid="execution-detail-close"
                  >
                    <X size={16} aria-hidden="true" />
                  </Button>
                )}
              </div>
            </div>
          </Surface.Header>
          <Surface.Body>
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
              {fileName && (
                <div className="col-span-2">
                  <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.FILE')}</dt>
                  <dd className="mt-0.5 break-all text-text" data-testid="execution-file-name">
                    {inputAssetId ? (
                      <Link
                        to="/assets/$assetId"
                        params={{ assetId: inputAssetId }}
                        className="text-primary hover:underline"
                      >
                        {fileName}
                      </Link>
                    ) : (
                      fileName
                    )}
                  </dd>
                </div>
              )}
              <div>
                <dt className="text-text-secondary">
                  {t('PIPELINES.EXECUTIONS.TABLE.EXECUTION_ID')}
                </dt>
                <dd className="font-mono text-xs text-text mt-0.5">{execution.executionId}</dd>
              </div>
              <div>
                <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.PIPELINE')}</dt>
                <dd className="text-text mt-0.5">
                  {/* The NAME goes to the pipeline itself; the header's "view on
                      canvas" goes to THIS RUN replayed on it. Two different
                      destinations, so both earn their place. */}
                  <Link
                    to="/workflows/canvas/$pipelineId"
                    params={{ pipelineId: execution.pipelineId }}
                    className="text-primary hover:underline"
                  >
                    {execution.pipelineName}
                  </Link>
                  {execution.pipelineVersion != null && (
                    <span className="ml-1.5 text-text-secondary">
                      {t('PIPELINES.EXECUTIONS.TABLE.VERSION_VALUE', {
                        version: execution.pipelineVersion,
                      })}
                    </span>
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.STARTED')}</dt>
                <dd className="text-text mt-0.5">
                  {execution.startTime ? formatRunTimestamp(execution.startTime) : '—'}
                </dd>
              </div>
              <div>
                <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.DURATION')}</dt>
                <dd className="text-text mt-0.5">
                  {execution.durationSeconds != null
                    ? formatElapsed(execution.durationSeconds * 1000)
                    : '—'}
                </dd>
              </div>
            </dl>
          </Surface.Body>
        </Surface>

        {/* Error details: the failed step and ITS error first. */}
        {hasFailed && (failedStep || execution.errorType || execution.errorMessage) && (
          <Surface variant="card">
            <Surface.Header>
              <h3 className="text-base font-medium text-text">
                {t('PIPELINES.EXECUTIONS.DETAIL.ERROR')}
              </h3>
            </Surface.Header>
            <Surface.Body>
              <dl className="space-y-2 text-sm">
                {failedStep && (
                  <div data-testid="execution-failed-step">
                    <dt className="text-text-secondary">
                      {t('PIPELINES.EXECUTIONS.DETAIL.FAILED_STEP')}
                    </dt>
                    <dd className="mt-0.5 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => goToStep(failedStep.stepName)}
                        className="font-medium text-primary hover:underline"
                        data-testid="execution-go-to-failed-step"
                      >
                        {failedStepLabel}
                      </button>
                      {failedStep.errorType && (
                        <Badge variant="danger">{failedStep.errorType}</Badge>
                      )}
                    </dd>
                  </div>
                )}
                {failedStep?.errorMessage && (
                  <div>
                    <dt className="text-text-secondary">
                      {t('PIPELINES.EXECUTIONS.DETAIL.ERROR_MESSAGE')}
                    </dt>
                    <dd className="mt-0.5" data-testid="execution-failed-step-message">
                      <ExecutionErrorMessage
                        raw={failedStep.errorMessage}
                        outerErrorType={failedStep.errorType}
                      />
                    </dd>
                  </div>
                )}
                {/* The run-level record. Shown in full when no step explains the
                    failure; otherwise kept, smaller, as what the run itself reported. */}
                {!failedStep?.errorMessage && execution.errorType && (
                  <div>
                    <dt className="text-text-secondary">
                      {t('PIPELINES.EXECUTIONS.DETAIL.ERROR_TYPE')}
                    </dt>
                    <dd className="mt-0.5">
                      <Badge variant="danger">{execution.errorType}</Badge>
                    </dd>
                  </div>
                )}
                {!failedStep?.errorMessage && execution.errorMessage && (
                  <div>
                    <dt className="text-text-secondary">
                      {t('PIPELINES.EXECUTIONS.DETAIL.ERROR_MESSAGE')}
                    </dt>
                    {/* The SFN cause is usually a serialized Lambda error
                        payload, not prose. ExecutionErrorMessage ranks its
                        parts — sentence first, stack and full payload behind
                        disclosures — rather than printing the blob. */}
                    <dd className="mt-0.5">
                      <ExecutionErrorMessage
                        raw={execution.errorMessage}
                        outerErrorType={execution.errorType}
                      />
                    </dd>
                  </div>
                )}
                {failedStep?.errorMessage && (execution.errorType || execution.errorMessage) && (
                  <div className="text-xs text-text-secondary" data-testid="execution-run-error">
                    <dt className="inline">{t('PIPELINES.EXECUTIONS.DETAIL.RUN_REPORTED')} </dt>
                    <dd className="inline">
                      {[execution.errorType, execution.errorMessage].filter(Boolean).join(': ')}
                    </dd>
                  </div>
                )}
                {execution.failedStateName && (
                  <div>
                    <dt className="text-text-secondary">
                      {t('PIPELINES.EXECUTIONS.DETAIL.FAILED_STATE')}
                    </dt>
                    <dd className="font-mono text-xs text-text mt-0.5">
                      {execution.failedStateName}
                    </dd>
                  </div>
                )}
              </dl>
            </Surface.Body>
          </Surface>
        )}

        {/* Involved assets — input/subject + produced/output, each
            linked and (when displayable media) playable; produced settles
            asynchronously so a running run shows a "resolving" affordance.

            Collapsed when the host surface is already scoped to an asset: this
            drawer is opened from a run card whose produced list IS this section,
            so on arrival it restated the four rows the reader had just clicked,
            each stamped with the asset id they were already looking at. Still
            one keystroke away, because the INPUT half is not duplicated
            anywhere on that surface. */}
        {(hasAnyAsset || producedResolving) && (
          <Surface variant="card">
            {scopedAssetId ? (
              <details className="group" data-testid="involved-assets-disclosure">
                <summary
                  className={clsx(
                    'flex cursor-pointer list-none items-center gap-2 px-4 py-3',
                    'text-base font-medium text-text',
                    'hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                  )}
                >
                  {/* An explicit marker: `list-none` removes the native triangle,
                      and without a replacement a collapsed section reads as a
                      dead heading rather than something to open. */}
                  <ChevronRight
                    aria-hidden
                    className="h-4 w-4 shrink-0 text-text-tertiary transition-transform duration-150 group-open:rotate-90"
                  />
                  {t('PIPELINES.EXECUTIONS.DETAIL.ASSETS')}
                  <span className="text-xs font-normal text-text-tertiary">
                    {t('PIPELINES.EXECUTIONS.DETAIL.ASSETS_SCOPED_HINT')}
                  </span>
                </summary>
                <Surface.Body>
                  <InvolvedAssets
                    inputSubjects={inputRefs.length > 0 ? inputRefs : inputFallback}
                    producedAssets={producedRefs}
                    executionId={execution.executionId}
                    producedResolving={producedResolving}
                    hideProducedAssetLink
                  />
                </Surface.Body>
              </details>
            ) : (
              <>
                <Surface.Header>
                  <h3 className="text-base font-medium text-text">
                    {t('PIPELINES.EXECUTIONS.DETAIL.ASSETS')}
                  </h3>
                </Surface.Header>
                <Surface.Body>
                  <InvolvedAssets
                    inputSubjects={inputRefs.length > 0 ? inputRefs : inputFallback}
                    producedAssets={producedRefs}
                    executionId={execution.executionId}
                    producedResolving={producedResolving}
                  />
                </Surface.Body>
              </>
            )}
          </Surface>
        )}

        {/* Cost attribution. Gated on its own capability: a caller who can see
            that a run succeeded is not automatically entitled to what it spent,
            and rendering the panel without the grant would only ever show a 403. */}
        {canViewCosts && <ExecutionCostPanel executionId={execution.executionId} />}

        {/* Step timeline — populated from SFN history. */}
        <Surface variant="card">
          <Surface.Header>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-base font-medium text-text">
                {t('PIPELINES.EXECUTIONS.DETAIL.STEPS')}
              </h3>
              {internalCount > 0 && (
                <Switch
                  isSelected={showInternal}
                  onChange={setShowInternal}
                  data-testid="show-internal-steps"
                >
                  <span className="text-xs text-text-secondary">
                    {t('PIPELINES.EXECUTIONS.DETAIL.SHOW_INTERNAL_STEPS', { count: internalCount })}
                  </span>
                </Switch>
              )}
            </div>
          </Surface.Header>
          <Surface.Body>
            {timelineLoading ? (
              <div className="flex items-center justify-center py-6">
                <Spinner size="md" />
              </div>
            ) : listedSteps.length > 0 ? (
              <StepTimeline
                steps={listedSteps}
                stepMeta={stepMeta}
                anchorStepName={stepName}
                focus={focus}
                renderRowBody={(step: TimelineEntry) => {
                  const landed = landedOn[step.stepName];
                  const childExecutionId = childExecutionIdForStep(step);
                  const failed = FAILED_STEP_STATUSES.has(step.status);
                  const reusedFrom = step.reusedFromExecutionId;
                  // NOTE: there is deliberately no early return here any more.
                  // Every step gets an inspector, because "what did this
                  // succeeded step actually produce, and what did it log" is
                  // just as often the question as "why did this one fail".
                  return (
                    <div className="mt-2 border-t border-border pt-2">
                      {failed && (
                        /* Error class + message from error.json plus retry
                           state. This is a SUMMARY, not a document — it stays
                           above the inspector rather than becoming a tab. */
                        <StepErrorDisplay step={step} attemptCount={step.attemptCount} />
                      )}
                      {/* Logs, documents and upstream links for this step. Lazy:
                          nothing is fetched until the row is expanded. */}
                      <StepInspectorPanel
                        // Remounted when a link lands here, so it opens: the
                        // reader followed the link to read this step.
                        key={landed !== undefined ? `landed-${landed}` : 'row'}
                        pipelineId={execution.pipelineId}
                        executionId={execution.executionId}
                        step={step}
                        defaultOpen={landed !== undefined || step.stepName === stepName}
                        defaultTab={landed !== undefined ? undefined : tab}
                        onSelectStep={goToStep}
                      />
                      {/* "reused from" provenance: the
                          honest answer to "where did this output actually
                          come from" — producing execution reachable. */}
                      {reusedFrom && (
                        <button
                          type="button"
                          onClick={() => onDrillIn(reusedFrom)}
                          className="mt-2 inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-bg-hover hover:text-text"
                          data-testid="reused-from-link"
                        >
                          <ArrowUpRight size={13} aria-hidden="true" />
                          {t('PIPELINES.EXECUTIONS.DETAIL.VIEW_PRODUCING_EXECUTION')}
                          <span className="font-mono">{reusedFrom}</span>
                        </button>
                      )}
                      {/* Composition drill-through: a sub-pipeline
                          step links into its child execution (breadcrumb back). */}
                      {childExecutionId && (
                        <button
                          type="button"
                          onClick={() => onDrillIn(childExecutionId)}
                          className="mt-2 inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-bg-hover hover:text-text"
                          data-testid="child-execution-link"
                        >
                          <ArrowUpRight size={13} aria-hidden="true" />
                          {t('PIPELINES.EXECUTIONS.DETAIL.VIEW_CHILD_EXECUTION')}
                          <span className="font-mono">{childExecutionId}</span>
                        </button>
                      )}
                    </div>
                  );
                }}
              />
            ) : (
              <p className="text-sm text-text-secondary">
                {t('PIPELINES.EXECUTIONS.DETAIL.STEPS_PLACEHOLDER')}
              </p>
            )}
          </Surface.Body>
        </Surface>
      </div>
    </div>
  );
}

/**
 * ReplayNodeDetail — the step panel on the run canvas.
 *
 * Opening a node shows its as-ran identity (node type@semantic-version), how it
 * ended, its timing, and — through the SHARED StepInspector — its documents,
 * calls and logs, exactly as the execution-detail timeline shows them. Two
 * implementations of "show me this step" would drift, and the drifting one is
 * whichever an operator reaches for at 3am.
 *
 * It is a panel beside the graph, not a modal. A modal dimmed the canvas and had
 * to be closed before the next node could be clicked, which made "compare this
 * step with the one before it" a close-and-reopen loop. Here a click on another
 * node simply replaces the contents, and the last inspector tab the reader chose
 * (Logs, say) is kept, so walking down a failed run's steps reads their logs in
 * turn.
 *
 * A failed step opens on its logs, with the error summary above them — the run
 * page already does this, and the drawer used to show neither.
 */

import { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { Button, Dialog, Spinner } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { formatElapsed } from '@/shared/utils';
import { formatRunTimestamp } from '@/features/pipelines/components/runStepModel';
import {
  AttemptPicker,
  StatusPill,
  StepErrorDisplay,
  StepInspector,
  mediaKindFromUrl,
} from '@/features/pipelines';
import { useAssetPlaybackUrl } from '@/features/asset-detail/api/playback';
import { RunAssetsList } from './RunAssetsList';
import { MediaPreviewModal } from '@/features/pipelines/components/MediaPreviewModal';
import type { NodeStatus as ExecNodeStatus, StepExecution } from '@/features/pipelines/types';

export interface ReplayNodeDetailData {
  /** Node display label. */
  label: string;
  /** `nodeType@version` (as-ran semantic version). */
  typeVersion: string;
  /** Canonical execution step status (8-state), or undefined if it never ran. */
  status?: ExecNodeStatus;
  startTime?: string;
  endTime?: string;
  durationLabel?: string;
  /** The run's involved assets (subject + produced), for playback. */
  assetIds: string[];
  /**
   * Step identity, present only for a node that actually ran. All three are
   * required to reach the step's evidence, which is why the inspector is
   * rendered conditionally rather than with placeholder ids: a node that never
   * executed has no logs or documents to offer, and pretending otherwise would
   * produce a 404 behind a button.
   */
  pipelineId?: string;
  executionId?: string;
  stepName?: string;
  /** Redrive epoch of the attempt being shown. */
  attempt?: number;
  /** How many attempts the step made, when more than one. */
  attemptCount?: number;
  /**
   * The recorded step (its latest attempt), for the error summary of a failed
   * one, with every earlier attempt when it was re-driven.
   */
  step?: StepExecution & { attemptCount?: number; attempts?: StepExecution[] };
  /** Display name of the step whose failure stopped this one (an `aborted` step). */
  stoppedBy?: string;
  /** A conditional step: the branch this run left by, as the author named it. */
  branchTaken?: string;
}

interface ReplayNodeDetailProps {
  detail: ReplayNodeDetailData | null;
  onClose: () => void;
  /** Deep link: inspector tab to open (e.g. `logs`). */
  defaultTab?: string;
  /** Reported when the visible tab changes, so the route can sync the URL. */
  onTabChange?: (tabId: string) => void;
  /** Open another step of this run (makes the Upstream tab's names links). */
  onSelectStep?: (stepName: string) => void;
}

/** Statuses that carry an error worth putting above the evidence. */
const ERROR_STATUSES = new Set(['failed', 'timed_out']);

export function ReplayNodeDetail({
  detail: latest,
  onClose,
  defaultTab,
  onTabChange,
  onSelectStep,
}: ReplayNodeDetailProps) {
  const { t } = useI18n(['workflows', 'common']);
  const [previewAssetId, setPreviewAssetId] = useState<string | null>(null);
  // Escape closes this panel, and only this panel. The app layout also listens
  // for Escape (on `document`, to close its side menus), so with the panel open
  // the key folded the navigation away and left the panel standing. Caught in
  // the capture phase and stopped, so the layout never sees it. An open dialog,
  // menu or list keeps the key: Escape belongs to the innermost thing first.
  const isOpen = latest !== null;
  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"], [role="menu"], [role="listbox"]')) return;
      event.stopPropagation();
      onClose();
    };
    document.addEventListener('keydown', onKeyDown, true);
    return () => document.removeEventListener('keydown', onKeyDown, true);
  }, [isOpen, onClose]);
  // The tab the reader last chose, carried to the next node they open.
  const [lastTab, setLastTab] = useState<string | undefined>(undefined);
  // An earlier attempt the reader chose, remembered against the step it belongs
  // to so opening another node starts on that node's latest attempt.
  const [picked, setPicked] = useState<{ stepName: string; attempt: number } | null>(null);

  // What the panel shows: the latest attempt as handed in, or — when the reader
  // picked an earlier one of THIS step — that attempt's own status and timing.
  const earlier =
    latest && picked && picked.stepName === latest.stepName && picked.attempt !== latest.attempt
      ? latest.step?.attempts?.find((attempt) => attempt.attempt === picked.attempt)
      : undefined;
  const detail: ReplayNodeDetailData | null =
    latest && earlier
      ? {
          ...latest,
          status: earlier.status,
          startTime: earlier.startTime,
          endTime: earlier.endTime,
          durationLabel: formatElapsed(earlier.durationMs) || undefined,
          attempt: earlier.attempt,
          step: { ...latest.step, ...earlier },
          // "Stopped because X failed" describes the run's final attempt.
          stoppedBy: undefined,
        }
      : latest;

  const failed = detail?.status !== undefined && ERROR_STATUSES.has(detail.status);

  // Facts read once about this step and the run it belongs to. They sit in the
  // inspector's own tab strip rather than above it, so the step's evidence is
  // not pushed down the panel by them. The run's assets are the same under every
  // node, so they are folded away here instead of repeated on each.
  const overview = detail ? (
    <div className="space-y-4" data-testid="replay-node-overview">
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
        <div>
          <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.STARTED')}</dt>
          <dd className="mt-0.5 text-text">
            {detail.startTime ? formatRunTimestamp(detail.startTime) : '—'}
          </dd>
        </div>
        <div>
          <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.ENDED')}</dt>
          <dd className="mt-0.5 text-text">
            {detail.endTime ? formatRunTimestamp(detail.endTime) : '—'}
          </dd>
        </div>
        <div>
          <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.DURATION')}</dt>
          <dd className="mt-0.5 text-text">{detail.durationLabel ?? '—'}</dd>
        </div>
        {/* Which way a conditional step sent the run. */}
        {detail.branchTaken && (
          <div data-testid="replay-node-branch-taken">
            <dt className="text-text-secondary">{t('CANVAS.EXECUTION.BRANCH_TAKEN')}</dt>
            <dd className="mt-0.5 text-text">{detail.branchTaken}</dd>
          </div>
        )}
      </dl>
      <RunAssetsList assetIds={detail.assetIds} onPreview={setPreviewAssetId} />
    </div>
  ) : null;

  return (
    <>
      {detail && (
        <aside
          className={[
            // The overlay tier: the panel floats over canvas nodes it cannot know
            // about, and the raised fill let them show through its text.
            surfaceClasses('overlay', { rounded: 'lg' }),
            // Below the run actions, above the transport; the graph stays clickable.
            'absolute right-3 top-14 bottom-20 z-30 flex w-[min(30rem,calc(100%-1.5rem))] flex-col',
          ].join(' ')}
          aria-label={t('CANVAS.EXECUTION.NODE_DETAIL')}
          data-testid="replay-node-detail"
        >
          <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-3">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <h3 className="truncate text-base font-semibold text-text">{detail.label}</h3>
                <p className="mt-0.5 truncate font-mono text-xs text-text-secondary">
                  {detail.typeVersion}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                {detail.status && <StatusPill status={detail.status} />}
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={onClose}
                  aria-label={t('common:ACCESSIBILITY.CLOSE_PANEL')}
                  data-testid="replay-node-close"
                >
                  <X size={16} aria-hidden="true" />
                </Button>
              </div>
            </div>

            {/* A stopped step says so, and says it is not at fault. */}
            {detail.status === 'aborted' && (
              <p
                className="rounded-md border border-dashed border-border px-2 py-1.5 text-xs text-text-secondary"
                role="note"
                data-testid="replay-node-stopped"
              >
                {detail.stoppedBy
                  ? t('CANVAS.EXECUTION.STOPPED_BY', { step: detail.stoppedBy })
                  : t('CANVAS.EXECUTION.STOPPED_HINT')}
              </p>
            )}

            {/* A re-driven step has one attempt per redrive, each with its own
                outcome, documents and logs. Renders nothing for a single attempt. */}
            {detail.stepName && (
              <AttemptPicker
                attempts={latest?.step?.attempts}
                value={detail.attempt ?? 0}
                onChange={(attempt) => setPicked({ stepName: detail.stepName!, attempt })}
              />
            )}

            {/* The error class and message, as the run page shows them. */}
            {failed && detail.step && (
              <StepErrorDisplay step={detail.step} attemptCount={detail.attemptCount} />
            )}

            {/* Logs, outputs and documents — the same inspector the execution
                detail timeline renders. Only for a node that actually ran. */}
            {detail.pipelineId && detail.executionId && detail.stepName && (
              <div className="border-t border-border pt-3">
                <StepInspector
                  // Remounted per step, so one step's loading state and scroll
                  // never leak into the next; the chosen tab is carried by hand.
                  key={`${detail.stepName}#${detail.attempt ?? 0}`}
                  pipelineId={detail.pipelineId}
                  executionId={detail.executionId}
                  step={{
                    stepName: detail.stepName,
                    attempt: detail.attempt ?? 0,
                    status: detail.status ?? 'succeeded',
                  }}
                  defaultTab={lastTab ?? defaultTab ?? (failed ? 'logs' : undefined)}
                  onTabChange={(tabId) => {
                    setLastTab(tabId);
                    onTabChange?.(tabId);
                  }}
                  onSelectStep={onSelectStep}
                  overview={overview}
                />
              </div>
            )}

            {/* A node that never ran has no inspector to hold the overview. */}
            {!(detail.pipelineId && detail.executionId && detail.stepName) && overview}
          </div>
        </aside>
      )}

      {previewAssetId && (
        <AssetMediaPreview assetId={previewAssetId} onClose={() => setPreviewAssetId(null)} />
      )}
    </>
  );
}

/** Resolves the asset's playable URL then shows it in the media modal. */
function AssetMediaPreview({ assetId, onClose }: { assetId: string; onClose: () => void }) {
  const { t } = useI18n('workflows');
  const { data: url, isLoading } = useAssetPlaybackUrl(assetId);

  if (isLoading) {
    return (
      <Dialog isOpen onClose={onClose} size="lg" aria-label={t('CANVAS.EXECUTION.MEDIA_PREVIEW')}>
        <div className="flex items-center justify-center py-16">
          <Spinner size="lg" />
        </div>
      </Dialog>
    );
  }

  return (
    <MediaPreviewModal
      isOpen
      onClose={onClose}
      // Classify from the resolved URL rather than assuming video. A still image
      // rendered into a <video> element shows an empty player, which reads as
      // "this asset is broken" when it is simply not a video.
      media={{ url: url || undefined, kind: mediaKindFromUrl(url), label: assetId }}
      allowed={Boolean(url)}
    />
  );
}

/**
 * ReplayNodeDetail — the node-click step-detail drawer for Visual Replay
 * (Visual Replay). Opening a node in replay shows its as-ran identity
 * (node type@semantic-version), run status + timing (start/end/duration), and
 * the execution's subject/produced assets with a playable media preview
 * (reuses the asset-detail resolve→sign→CloudFront playback path).
 *
 * It also hosts the SHARED StepInspector, so a node's logs, outputs and
 * documents are reachable from the canvas exactly as they are from the
 * execution-detail timeline. Two implementations of "show me this step" would
 * drift, and the drifting one is whichever an operator reaches for at 3am.
 */

import { useState } from 'react';
import { Play } from 'lucide-react';
import { Dialog, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { formatDateTime } from '@/shared/utils';
import { StatusPill, StepInspector, mediaKindFromUrl } from '@/features/pipelines';
import { useAssetPlaybackUrl } from '@/features/asset-detail/api/playback';
import { MediaPreviewModal } from '@/features/pipelines/components/MediaPreviewModal';
import type { NodeStatus as ExecNodeStatus } from '@/features/pipelines/types';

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
}

interface ReplayNodeDetailProps {
  detail: ReplayNodeDetailData | null;
  onClose: () => void;
  /** Deep link: inspector tab to open (e.g. `logs`). */
  defaultTab?: string;
  /** Reported when the visible tab changes, so the route can sync the URL. */
  onTabChange?: (tabId: string) => void;
}

export function ReplayNodeDetail({
  detail,
  onClose,
  defaultTab,
  onTabChange,
}: ReplayNodeDetailProps) {
  const { t } = useI18n(['workflows', 'common']);
  const [previewAssetId, setPreviewAssetId] = useState<string | null>(null);

  return (
    <>
      <Dialog
        isOpen={detail !== null}
        onClose={onClose}
        placement="right"
        size="md"
        aria-label={t('CANVAS.EXECUTION.NODE_DETAIL')}
      >
        {detail && (
          <div className="space-y-4 p-1" data-testid="replay-node-detail">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <h3 className="truncate text-base font-semibold text-text">{detail.label}</h3>
                <p className="mt-0.5 font-mono text-xs text-text-secondary">{detail.typeVersion}</p>
              </div>
              {detail.status && <StatusPill status={detail.status} />}
            </div>

            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
              <div>
                <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.STARTED')}</dt>
                <dd className="mt-0.5 text-text">
                  {detail.startTime ? formatDateTime(detail.startTime) : '—'}
                </dd>
              </div>
              <div>
                <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.TABLE.DURATION')}</dt>
                <dd className="mt-0.5 text-text">{detail.durationLabel ?? '—'}</dd>
              </div>
            </dl>

            {/* Assets processed by this run — playable if displayable media. */}
            <div>
              <h4 className="mb-2 text-sm font-medium text-text">
                {t('PIPELINES.EXECUTIONS.TABLE.ASSETS')}
              </h4>
              {detail.assetIds.length === 0 ? (
                <p className="text-sm text-text-secondary">
                  {t('PIPELINES.EXECUTIONS.TABLE.ASSETS_NONE')}
                </p>
              ) : (
                <ul className="space-y-1.5">
                  {detail.assetIds.map((assetId) => (
                    <li key={assetId}>
                      <button
                        type="button"
                        onClick={() => setPreviewAssetId(assetId)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text transition-colors hover:bg-surface-bg-hover"
                      >
                        <Play size={13} aria-hidden="true" />
                        <span className="font-mono">{assetId}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {/* Logs, outputs and documents — the same inspector the execution
                detail timeline renders. Only for a node that actually ran. */}
            {detail.pipelineId && detail.executionId && detail.stepName && (
              <div className="border-t border-border pt-3">
                <StepInspector
                  pipelineId={detail.pipelineId}
                  executionId={detail.executionId}
                  step={{
                    stepName: detail.stepName,
                    attempt: detail.attempt ?? 0,
                    status: detail.status ?? 'succeeded',
                  }}
                  defaultTab={defaultTab}
                  onTabChange={onTabChange}
                />
              </div>
            )}
          </div>
        )}
      </Dialog>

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

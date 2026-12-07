/**
 * SegmentRail — the per-segment navigation + decision-state rail.
 *
 * Renders `assets[].subjects[]` with labels, extents and
 * per-subject decision state. Clicking a subject snaps the viewer by its extent kind
 * (time → `seekTo`, page → `seekToPage`, region → its frame), NOT the viewer type.
 * The clicked subject becomes the active subject in the workspace store, which the
 * annotation toolbar reads to default new annotations' `subjectKey`.
 */

import { clsx } from 'clsx';
import { CheckCircle2, Circle, XCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { ReviewAsset, SubjectDecision, SubjectDecisionState } from '../../types/review';
import { subjectKeyOf } from '../../utils/subjects';
import { describeExtent, extentDurationMs } from '@/features/asset-bin/utils/toBinItem';
import { formatDuration } from '@/shared/utils/format';
import type { AssetViewerHandle } from '../viewers/types';
import { snapToSegment } from './segment-nav';

interface SegmentRailProps {
  assets: ReviewAsset[];
  segmentStates: Record<string, SubjectDecisionState>;
  activeSegmentId: string | null;
  viewer: AssetViewerHandle | null;
  onActivate: (segmentId: string) => void;
}

const DECISION_ICON: Record<SubjectDecision, typeof Circle> = {
  undecided: Circle,
  approved: CheckCircle2,
  rejected: XCircle,
};

const DECISION_CLASS: Record<SubjectDecision, string> = {
  undecided: 'text-text-secondary',
  approved: 'text-success',
  rejected: 'text-danger',
};

export function SegmentRail({
  assets,
  segmentStates,
  activeSegmentId,
  viewer,
  onActivate,
}: SegmentRailProps) {
  const { t } = useI18n('review');

  const rows = assets.flatMap((asset) =>
    asset.subjects.map((segment) => ({ asset, segment, key: subjectKeyOf(segment) }))
  );

  if (rows.length === 0) return null;

  return (
    <div className="flex flex-col" aria-label={t('WORKSPACE.SEGMENTS.TITLE')}>
      <h3 className="border-b border-border px-3 py-2 text-sm font-semibold text-text">
        {t('WORKSPACE.SEGMENTS.TITLE')}
      </h3>
      <ul className="space-y-1 overflow-auto p-2">
        {rows.map(({ asset, segment, key }) => {
          const state = segmentStates[key]?.decision ?? 'undecided';
          const Icon = DECISION_ICON[state];
          const active = key === activeSegmentId;
          const extent = describeExtent(segment.ref.extent);
          const durationMs = extentDurationMs(segment.ref.extent);
          const duration = durationMs !== null ? formatDuration(durationMs / 1000) : '';
          return (
            <li key={key}>
              <button
                type="button"
                onClick={() => {
                  snapToSegment(viewer, asset, key);
                  onActivate(key);
                }}
                aria-current={active}
                className={clsx(
                  'flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
                  active
                    ? 'bg-primary/10 text-text'
                    : 'text-text-secondary hover:bg-[var(--surface-bg-hover)]'
                )}
              >
                <Icon
                  size={14}
                  className={clsx('mt-0.5 shrink-0', DECISION_CLASS[state])}
                  aria-hidden
                />
                {/* Two lines, so neither the label nor the time range is squeezed out by
                    the other in a narrow rail: what it is, then where it is. */}
                <span className="min-w-0 flex-1">
                  <span className="flex items-baseline gap-2">
                    <span
                      className={clsx(
                        'min-w-0 flex-1 truncate',
                        active ? 'text-text' : 'text-text'
                      )}
                      title={segment.label || extent}
                    >
                      {segment.label || extent}
                    </span>
                    <span className={clsx('shrink-0 text-[11px]', DECISION_CLASS[state])}>
                      {t(`SEGMENT_DECISION.${state.toUpperCase()}`)}
                    </span>
                  </span>
                  {segment.label && (
                    <span
                      className="mt-0.5 block whitespace-nowrap text-[11px] tabular-nums text-text-tertiary"
                      data-testid="segment-rail-extent"
                    >
                      {extent}
                      {duration ? ` · ${duration}` : ''}
                    </span>
                  )}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

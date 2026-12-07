/**
 * Who and what wrote a lane's segments, grouped by distinct source.
 *
 * A lane version is written whole, but its rows can come from more than one
 * writer (a pipeline run plus a person's edits, say). This lists each distinct
 * combination of actor, run, model and time once. It used to sit in the lane's
 * own "Provenance & lineage" disclosure; it now renders inside the version row
 * the lane is showing, in the version history, next to that version's stamp.
 *
 * The run link lives here too because both the lane rows and this list use it,
 * and the version panel cannot import the tab that mounts it.
 */

import { useI18n } from '@/i18n';
import type { SegmentItem } from '../../../api/segments';
import { useWorkflowWriter } from '../../../api/writer-label';
import { OpenRunLink } from '../asset-metadata/OpenRunLink';
import type { SegmentSource } from './useSegmentSources';

/**
 * A row's run fact as a link: the pipeline name, to the canvas replay at the
 * step that wrote the row. Falls back to the id tail while unresolved or when
 * the execution is gone — never a link to nowhere.
 */
export function SegmentRunLink({
  item,
  fallback,
  title,
}: {
  item: SegmentItem;
  fallback: string;
  title?: string;
}) {
  const writer = useWorkflowWriter({
    executionId: item.executionId,
    createdByRunId: item.createdByRunId,
  });
  return (
    <span title={title} className="min-w-0 truncate" data-provenance="run">
      <OpenRunLink
        writer={writer}
        fallback={fallback}
        stopPropagation
        className={writer.link ? undefined : 'font-mono'}
        data-testid={`row-run-${item.id}`}
      />
    </span>
  );
}

export function LaneSegmentSources({
  sources,
  className,
}: {
  sources: readonly SegmentSource[];
  className?: string;
}) {
  const { t } = useI18n(['assets']);
  if (sources.length === 0) return null;
  return (
    <div className={className} data-testid="lane-segment-sources">
      <p className="mb-1 text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
        {t('DETAIL.SHELL.METADATA.PROVENANCE_ROW_SOURCES')}
      </p>
      <div className="space-y-1 text-[10px] text-text-tertiary">
        {sources.map(({ item, facts }) => (
          <div
            key={item.id}
            className="flex flex-wrap items-center gap-x-2 gap-y-1"
            data-testid={`segment-provenance-source-${item.id}`}
          >
            {facts.map((fact) => (
              <span key={fact.kind} className="flex items-center gap-1">
                {fact.kind === 'run' ? (
                  <SegmentRunLink item={item} fallback={fact.text} title={fact.title} />
                ) : (
                  <span title={fact.title} data-provenance={fact.kind}>
                    {fact.text}
                  </span>
                )}
              </span>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

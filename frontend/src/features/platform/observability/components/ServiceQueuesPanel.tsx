/**
 * ServiceQueuesPanel — depth and oldest-age history for one service's queues.
 *
 * One card per queue **with its dead-letter queue**, not one card per SQS
 * resource. A main queue and the DLQ that catches its failures are read together
 * ("did the backlog drain, and did anything fail out while it did?"), so the DLQ's
 * depth is plotted as a second line on the same depth chart. A runtime pipeline's
 * card adds its step DLQ as a third line. Lambda failure destinations, which have
 * no source queue, keep a card of their own.
 *
 * Each meaning keeps one colour on every card — waiting, dead-letter, step
 * dead-letter — rather than taking the next palette slot, which drew a lone
 * dead-letter line in the "waiting" colour.
 *
 * Cards with no traffic in the window start collapsed and sort last: on a quiet
 * service a page of flat-zero charts buried the one card that had something.
 */

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Spinner, Surface } from '@/shared/components/ui/primitives';
import { seriesColor, type TimelineMarker } from '@/shared/components/charts';
import { formatDuration } from '@/shared/utils/format';
import type { MetricSeries, ServiceQueueSeries } from '../types';
import { commonNamePrefix, pairQueues, rowDlqs, type QueuePair } from '../utils/queues';
import { MetricPanel } from './MetricPanel';

export interface ServiceQueuesPanelProps {
  queues: ServiceQueueSeries[];
  isLoading: boolean;
  isError: boolean;
  /** Deploy/alarm annotations overlaid on every queue's charts. */
  markers?: TimelineMarker[];
}

/** Fixed per-meaning colours, so a line means the same thing on every card. */
const COLOR = { waiting: seriesColor(0), failed: seriesColor(1), stepFailed: seriesColor(2) };

/** One queue's series for `metric`, relabelled, re-keyed and coloured to share a chart. */
function relabel(
  queue: ServiceQueueSeries | undefined,
  metric: string,
  key: string,
  label: string,
  color: string
): MetricSeries[] {
  const found = queue?.series.find((series) => series.metric === metric);
  return found ? [{ ...found, metric: key, label, color }] : [];
}

/** True when any queue on the card had a non-zero point in the window. */
function hasTraffic(pair: QueuePair<ServiceQueueSeries>): boolean {
  return [pair.main, ...rowDlqs(pair)].some((queue) =>
    queue?.series.some((series) => series.datapoints.some((point) => point.v > 0))
  );
}

export function ServiceQueuesPanel({
  queues,
  isLoading,
  isError,
  markers,
}: ServiceQueuesPanelProps) {
  const { t } = useI18n('settings');
  /** Operator overrides on top of the default (open iff the card had traffic). */
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  if (isLoading) {
    return (
      <div className="flex justify-center py-10">
        <Spinner size="sm" />
      </div>
    );
  }

  if (isError) {
    return (
      <p className="py-10 text-center text-sm text-danger">
        {t('PLATFORM_OBSERVABILITY.SERVICE.QUEUES_FAILED')}
      </p>
    );
  }

  if (queues.length === 0) {
    return (
      <p className="py-10 text-center text-sm text-text-secondary">
        {t('PLATFORM_OBSERVABILITY.SERVICE.NO_QUEUES')}
      </p>
    );
  }

  const prefix = commonNamePrefix(queues.map((queue) => queue.name));
  const display = (name: string) => (prefix ? name.slice(prefix.length) : name);
  const waitingLabel = t('PLATFORM_OBSERVABILITY.QUEUES.WAITING');
  const failedLabel = t('PLATFORM_OBSERVABILITY.QUEUES.FAILED');
  const stepFailedLabel = t('PLATFORM_OBSERVABILITY.QUEUES.STEP_FAILED');

  const cards = pairQueues(queues)
    .map((pair) => ({ pair, busy: hasTraffic(pair) }))
    // Cards with traffic first; within each half, the inventory's order.
    .sort((a, b) => Number(b.busy) - Number(a.busy));

  return (
    <div className="space-y-4">
      {cards.map(({ pair, busy }) => {
        const { name, main, dlq, stepDlq, pipeline } = pair;
        const open = expanded[name] ?? busy;
        const bodyId = `queue-card-${name}`;
        const series = [
          ...relabel(main, 'depth', 'depth', waitingLabel, COLOR.waiting),
          ...relabel(dlq, 'depth', 'dlqDepth', failedLabel, COLOR.failed),
          ...relabel(stepDlq, 'depth', 'stepDlqDepth', stepFailedLabel, COLOR.stepFailed),
          ...relabel(main, 'oldestAge', 'oldestAge', waitingLabel, COLOR.waiting),
          ...relabel(dlq, 'oldestAge', 'dlqOldestAge', failedLabel, COLOR.failed),
          ...relabel(stepDlq, 'oldestAge', 'stepDlqOldestAge', stepFailedLabel, COLOR.stepFailed),
        ];
        const companions = main ? rowDlqs(pair).map((queue) => display(queue.name)) : [];
        return (
          <Surface key={name} variant="card">
            <Surface.Header>
              {/* Disclosure pattern: the heading holds the toggle button. */}
              <h3 className="text-sm">
                <button
                  type="button"
                  aria-expanded={open}
                  aria-controls={bodyId}
                  onClick={() => setExpanded((current) => ({ ...current, [name]: !open }))}
                  className="flex w-full min-w-0 items-center gap-2 rounded text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
                >
                  {open ? (
                    <ChevronDown
                      aria-hidden="true"
                      className="h-4 w-4 shrink-0 text-text-secondary"
                    />
                  ) : (
                    <ChevronRight
                      aria-hidden="true"
                      className="h-4 w-4 shrink-0 text-text-secondary"
                    />
                  )}
                  <span
                    className={`min-w-0 truncate text-text ${pipeline ? 'font-medium' : 'font-mono'}`}
                    title={name}
                  >
                    {pipeline ?? display(name)}
                  </span>
                  {pipeline && (
                    <Badge variant="default" className="shrink-0 whitespace-nowrap">
                      {t('PLATFORM_OBSERVABILITY.QUEUES.PIPELINE')}
                    </Badge>
                  )}
                  {companions.length > 0 && !pipeline && (
                    <span
                      className="min-w-0 truncate font-mono text-xs text-text-secondary"
                      title={companions.join(', ')}
                    >
                      {t('PLATFORM_OBSERVABILITY.QUEUES.WITH_DLQ', { name: companions.join(', ') })}
                    </span>
                  )}
                  {!main && dlq && (
                    <Badge variant="warning" className="shrink-0 whitespace-nowrap">
                      {t('PLATFORM_OBSERVABILITY.QUEUES.FAILURE_DESTINATION')}
                    </Badge>
                  )}
                  {!busy && (
                    <span className="ml-auto shrink-0 text-xs font-normal text-text-secondary">
                      {t('PLATFORM_OBSERVABILITY.SERVICE.NO_TRAFFIC')}
                    </span>
                  )}
                </button>
              </h3>
            </Surface.Header>
            {open && (
              <Surface.Body id={bodyId}>
                <div className="grid gap-4 lg:grid-cols-2">
                  <MetricPanel
                    title={t('PLATFORM_OBSERVABILITY.SERVICE.QUEUE_DEPTH')}
                    series={series}
                    metrics={['depth', 'dlqDepth', 'stepDlqDepth']}
                    markers={markers}
                  />
                  <MetricPanel
                    title={t('PLATFORM_OBSERVABILITY.SERVICE.QUEUE_OLDEST_AGE')}
                    series={series}
                    metrics={['oldestAge', 'dlqOldestAge', 'stepDlqOldestAge']}
                    markers={markers}
                    height={180}
                  />
                </div>
                {/* Age is a duration; the chart plots raw seconds, and this note keeps the
                    axis honest without a bespoke second-axis formatter. */}
                <p className="mt-2 text-xs text-text-secondary">
                  {t('PLATFORM_OBSERVABILITY.SERVICE.QUEUE_AGE_UNIT', {
                    example: formatDuration(3600),
                  })}
                </p>
              </Surface.Body>
            )}
          </Surface>
        );
      })}
    </div>
  );
}

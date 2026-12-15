/**
 * ConnectorQueueDepths — the dead-letter queues a connector has beyond the platform's own.
 *
 * Reads the `queues` list of `GET /connectors/{id}/health` (the hooks queue's and each
 * declared worker function's dead-letter queue). A depth above zero is a message that failed
 * all its tries, so the queue reads "Needs attention"; a depth the platform could not read
 * (`null`) reads "Unknown", never zero. Renders nothing for a connector with no such queue.
 */

import { clsx } from 'clsx';
import { AlertTriangle, HelpCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Chip, Surface } from '@/shared/components/ui/primitives';
import type { ConnectorQueueDepth } from '../api';

export interface ConnectorQueueDepthsProps {
  queues: readonly ConnectorQueueDepth[] | undefined;
}

type QueueState = 'attention' | 'unknown' | 'empty';

/** The state a queue's depth reads as. */
export function queueState(depth: number | null): QueueState {
  if (depth === null || !Number.isFinite(depth)) return 'unknown';
  return depth > 0 ? 'attention' : 'empty';
}

const STATE_CLASSES: Record<QueueState, string> = {
  attention: 'bg-status-warning-bg text-status-warning-text',
  unknown: 'bg-status-info-bg text-status-info-text',
  empty: 'bg-status-success-bg text-status-success-text',
};

export function ConnectorQueueDepths({ queues }: ConnectorQueueDepthsProps) {
  const { t } = useI18n(['settings', 'common']);
  if (!queues || queues.length === 0) return null;

  return (
    <Surface variant="raised" className="space-y-3 p-4" data-testid="connector-queue-depths">
      <div>
        <h3 className="text-sm font-medium text-text">{t('CONNECTORS.QUEUES.TITLE')}</h3>
        <p className="text-xs text-text-secondary">{t('CONNECTORS.QUEUES.DESC')}</p>
      </div>
      <ul className="space-y-2">
        {queues.map((queue) => {
          const state = queueState(queue.depth);
          return (
            <li
              key={queue.queueName}
              className="flex flex-wrap items-center justify-between gap-2 text-sm"
              data-testid="connector-queue-depth"
              data-state={state}
            >
              <span className="min-w-0">
                <span className="text-text">
                  {t(`CONNECTORS.QUEUES.KIND.${queue.kind.toUpperCase()}`, {
                    defaultValue: queue.kind,
                  })}
                </span>{' '}
                <span className="break-all font-mono text-xs text-text-secondary">
                  {queue.queueName}
                </span>
              </span>
              <span className="flex items-center gap-2">
                <span
                  className={clsx(
                    'font-semibold',
                    state === 'attention' ? 'text-status-warning-text' : 'text-text'
                  )}
                  data-testid="connector-queue-depth-value"
                >
                  {queue.depth === null
                    ? t('CONNECTORS.QUEUES.UNKNOWN')
                    : queue.depth.toLocaleString()}
                </span>
                {state !== 'empty' && (
                  <Chip size="sm" className={clsx('px-2', STATE_CLASSES[state])}>
                    {state === 'attention' ? (
                      <AlertTriangle className="mr-1 h-3 w-3" aria-hidden="true" />
                    ) : (
                      <HelpCircle className="mr-1 h-3 w-3" aria-hidden="true" />
                    )}
                    {state === 'attention'
                      ? t('CONNECTORS.QUEUES.NEEDS_ATTENTION')
                      : t('CONNECTORS.QUEUES.UNKNOWN')}
                  </Chip>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </Surface>
  );
}

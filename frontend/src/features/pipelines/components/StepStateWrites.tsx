/**
 * StepStateWrites — the pipeline-state documents a step wrote.
 *
 * From the step row's `stateWrites` (`NodeRunCompleted.state_writes`): scope,
 * name, group, revision and size, never a value. Each entry links to the canvas
 * State browser at that document.
 */

import { Link } from '@tanstack/react-router';
import { Database } from 'lucide-react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import type { StepExecution } from '../types';
import { stateBytes } from '../model/pipelineStateSettings';

export interface StepStateWritesProps {
  pipelineId: string;
  executionId: string;
  step: Pick<StepExecution, 'stateWrites' | 'stateWritesTruncated' | 'nodeInstanceId'>;
}

export function StepStateWrites({ pipelineId, executionId, step }: StepStateWritesProps) {
  const { t } = useI18n('workflows');
  const writes = step.stateWrites ?? [];
  if (writes.length === 0) return null;
  return (
    <section
      className="mt-2 rounded-md border border-border bg-surface p-2"
      aria-label={t('STATE.STEP_WRITES')}
      data-testid="step-state-writes"
    >
      <h4 className="mb-1 flex items-center gap-1.5 text-xs font-medium text-text">
        <Database className="h-3.5 w-3.5" aria-hidden />
        {t('STATE.STEP_WRITES')}
      </h4>
      <ul className="flex flex-col gap-0.5">
        {writes.map((write) => {
          const size = stateBytes(write.sizeBytes);
          return (
            <li
              key={`${write.scope}:${write.group ?? ''}:${write.name}:${write.revision}`}
              className="flex flex-wrap items-center gap-1.5 text-xs text-text-secondary"
            >
              <span>{t(`STATE.SCOPE_${toKeySegment(write.scope)}`)}</span>
              {write.group && <span className="font-mono text-text">{write.group}</span>}
              <span className="font-mono text-text">{write.name}</span>
              <span>{t('STATE.REVISION', { revision: write.revision })}</span>
              {write.sizeBytes !== undefined && (
                <span>{t(`STATE.SIZE_${size.unit}`, { amount: size.amount })}</span>
              )}
              {write.overflow && <span>{t('STATE.OVERFLOW')}</span>}
              <Link
                to="/workflows/canvas/$pipelineId"
                params={{ pipelineId }}
                search={{
                  stateScope: write.scope,
                  stateName: write.name,
                  ...(write.group ? { stateGroup: write.group } : {}),
                  ...(write.scope === 'step' && step.nodeInstanceId
                    ? { stateInstanceId: step.nodeInstanceId }
                    : {}),
                  ...(write.scope === 'execution' ? { stateExecutionId: executionId } : {}),
                }}
                className="text-primary hover:underline"
              >
                {t('STATE.STEP_WRITE_OPEN')}
              </Link>
            </li>
          );
        })}
      </ul>
      {step.stateWritesTruncated && (
        <p className="mt-1 text-xs text-text-secondary">{t('STATE.STEP_WRITES_TRUNCATED')}</p>
      )}
    </section>
  );
}

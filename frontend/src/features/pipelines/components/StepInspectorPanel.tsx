/**
 * StepInspectorPanel — the collapsible disclosure that hosts a StepInspector.
 *
 * A timeline renders every step's row body eagerly, so mounting the inspector
 * inline would fire one document request per step on page open — dozens of
 * round trips (each doing S3 HEADs server-side) to answer a question nobody
 * asked yet. The disclosure is what keeps the cost proportional to interest:
 * nothing is fetched until a step is actually opened.
 *
 * Available on EVERY step, not only failures. "Why did this succeeded step
 * produce that?" is as common a question as "why did this one fail", and the
 * previous surface had no answer for it.
 */

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { AttemptPicker } from './AttemptPicker';
import { StepInspector } from './StepInspector';
import { StepStateWrites } from './StepStateWrites';
import type { StepExecution } from '../types';

export interface StepInspectorPanelProps {
  pipelineId: string;
  executionId: string;
  step: Pick<StepExecution, 'stepName' | 'attempt' | 'status'> &
    Partial<Pick<StepExecution, 'stateWrites' | 'stateWritesTruncated' | 'nodeInstanceId'>> & {
      /** Every recorded attempt, oldest first. More than one offers the picker. */
      attempts?: ReadonlyArray<Pick<StepExecution, 'attempt' | 'status'>>;
    };
  /** Open on mount — used by deep links that target this step. */
  defaultOpen?: boolean;
  /** Tab to select once open (deep links). */
  defaultTab?: string;
  /** Reported when the panel opens or closes, so a container can sync the URL. */
  onOpenChange?: (open: boolean) => void;
  /** Reported when the visible tab changes, so a container can sync the URL. */
  onTabChange?: (tabId: string) => void;
  /** Go to another step of this run (makes the Upstream tab's names links). */
  onSelectStep?: (stepName: string) => void;
}

export function StepInspectorPanel({
  pipelineId,
  executionId,
  step,
  defaultOpen = false,
  defaultTab,
  onOpenChange,
  onTabChange,
  onSelectStep,
}: StepInspectorPanelProps) {
  const { t } = useI18n('workflows');
  const [open, setOpen] = useState(defaultOpen);
  // An earlier attempt the reader chose to look at; the latest when unset.
  const [pickedAttempt, setPickedAttempt] = useState<number | undefined>(undefined);
  const picked = step.attempts?.find((attempt) => attempt.attempt === pickedAttempt);
  // The step object itself when nothing else was picked, so its identity is
  // stable for the inspector's queries.
  const shown =
    picked && picked.attempt !== step.attempt
      ? { ...step, attempt: picked.attempt, status: picked.status }
      : step;

  return (
    <div className="mt-2" data-testid="step-inspector-panel">
      <button
        type="button"
        onClick={() => {
          const next = !open;
          setOpen(next);
          onOpenChange?.(next);
        }}
        aria-expanded={open}
        className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
        data-testid="inspect-step-button"
      >
        {open ? (
          <ChevronDown size={13} aria-hidden="true" />
        ) : (
          <ChevronRight size={13} aria-hidden="true" />
        )}
        {open
          ? t('PIPELINES.EXECUTIONS.DETAIL.HIDE_STEP_DETAILS')
          : t('PIPELINES.EXECUTIONS.DETAIL.INSPECT_STEP')}
      </button>

      {open && (
        <div
          className="mt-2 rounded-md border border-border bg-surface p-2"
          role="region"
          aria-label={t('PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_TABS')}
        >
          <div className="mb-2 empty:hidden">
            <AttemptPicker
              attempts={step.attempts}
              value={shown.attempt}
              onChange={setPickedAttempt}
            />
          </div>
          <StepInspector
            // Remounted per attempt: each has its own documents and logs.
            key={shown.attempt}
            pipelineId={pipelineId}
            executionId={executionId}
            step={shown}
            defaultTab={defaultTab}
            onTabChange={onTabChange}
            onSelectStep={onSelectStep}
          />
          {/* Pipeline state this step wrote (names and revisions, never values). */}
          <StepStateWrites pipelineId={pipelineId} executionId={executionId} step={step} />
        </div>
      )}
    </div>
  );
}

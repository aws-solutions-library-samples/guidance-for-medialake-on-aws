/**
 * DeploymentProgress — Step-by-step deployment stage indicator.
 *
 * Shows deployment stages as a vertical progress list with
 * completed, current, and future stage states.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Surface, Spinner } from '@/shared/components/ui/primitives';
import type { PipelineStatus } from '../types';

// Constants

const DEPLOYMENT_STAGES: PipelineStatus[] = [
  'initializing',
  'validating',
  'creating_resources',
  'processing_nodes',
  'building_asl',
  'creating_state_machine',
  'creating_event_rules',
  'finalizing',
  'deployed',
];

// Types

interface DeploymentProgressProps {
  currentStage: PipelineStatus | null;
  error?: string | null;
}

type StageState = 'completed' | 'current' | 'future' | 'failed';

// Helpers

function getStageState(
  stage: PipelineStatus,
  currentStage: PipelineStatus | null,
  isFailed: boolean
): StageState {
  if (!currentStage) return 'future';

  const currentIndex = DEPLOYMENT_STAGES.indexOf(currentStage);
  const stageIndex = DEPLOYMENT_STAGES.indexOf(stage);

  if (isFailed && stage === currentStage) return 'failed';
  if (currentStage === 'deployed' && stage === 'deployed') return 'completed';
  if (stageIndex < currentIndex) return 'completed';
  if (stageIndex === currentIndex) return 'current';
  return 'future';
}

// Stage indicator icons

function StageIcon({ state }: { state: StageState }) {
  if (state === 'completed') {
    return (
      <div className="flex h-6 w-6 items-center justify-center rounded-full bg-success/20">
        <svg className="h-3.5 w-3.5 text-success" viewBox="0 0 20 20" fill="currentColor">
          <path
            fillRule="evenodd"
            d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z"
            clipRule="evenodd"
          />
        </svg>
      </div>
    );
  }

  if (state === 'current') {
    return (
      <div className="flex h-6 w-6 items-center justify-center">
        <Spinner size="sm" />
      </div>
    );
  }

  if (state === 'failed') {
    return (
      <div className="flex h-6 w-6 items-center justify-center rounded-full bg-danger/20">
        <svg className="h-3.5 w-3.5 text-danger" viewBox="0 0 20 20" fill="currentColor">
          <path
            fillRule="evenodd"
            d="M4.293 4.293a1 1 0 011.414 0L10 8.586l4.293-4.293a1 1 0 111.414 1.414L11.414 10l4.293 4.293a1 1 0 01-1.414 1.414L10 11.414l-4.293 4.293a1 1 0 01-1.414-1.414L8.586 10 4.293 5.707a1 1 0 010-1.414z"
            clipRule="evenodd"
          />
        </svg>
      </div>
    );
  }

  // future
  return (
    <div className="flex h-6 w-6 items-center justify-center rounded-full border border-[var(--surface-border)]">
      <div className="h-2 w-2 rounded-full bg-text-secondary" />
    </div>
  );
}

// Component

export function DeploymentProgress({ currentStage, error }: DeploymentProgressProps) {
  const { t } = useI18n('workflows');
  const isFailed = currentStage === 'failed' || !!error;

  return (
    <Surface variant="card" className="p-4">
      <h3 className="mb-4 text-sm font-semibold text-text">{t('PIPELINES.DEPLOYMENT.TITLE')}</h3>
      <div className="space-y-3">
        {DEPLOYMENT_STAGES.map((stage) => {
          const state = getStageState(stage, currentStage, isFailed);
          const stageKey = `PIPELINES.DEPLOYMENT.STAGE_${stage.toUpperCase()}` as const;

          return (
            <div key={stage} className="flex items-center gap-3">
              <StageIcon state={state} />
              <span
                className={clsx(
                  'text-sm',
                  state === 'completed' && 'text-success',
                  state === 'current' && 'font-medium text-primary',
                  state === 'future' && 'text-text-secondary',
                  state === 'failed' && 'font-medium text-danger'
                )}
              >
                {t(stageKey)}
              </span>
            </div>
          );
        })}
      </div>
      {error && <p className="mt-3 text-sm text-danger">{error}</p>}
    </Surface>
  );
}

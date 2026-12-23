/**
 * The self-hosted models a running import needs, as the job last heard from the Models
 * Service.
 *
 * The job asks for every model before it creates anything, holds off each pipeline that
 * needs a model still installing, and turns it on once the model is ready. A model that
 * fails, or is not ready within the wait, fails the import, so this panel is where a user
 * learns why a pipeline stayed off and what fixes it.
 */
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';

import type { JobModelState } from '../types';

const REASONS = new Set([
  'admin_required',
  'unavailable',
  'needs_repair',
  'refused',
  'removed',
  'out_of_range',
  'timed_out',
  'unreachable',
]);

export interface JobModelsPanelProps {
  models: JobModelState[];
  /** The job no longer runs, so a model still marked waiting is no longer watched. */
  settled: boolean;
}

export function JobModelsPanel({ models, settled }: JobModelsPanelProps) {
  const { t } = useI18n();
  if (models.length === 0) return null;
  return (
    <section
      className={`${surfaceClasses('raised')} p-4`}
      aria-labelledby="job-models-title"
      data-testid="job-models"
    >
      <p id="job-models-title" className="text-text text-sm font-medium">
        {t('templates:JOB.MODELS_TITLE')}
      </p>
      <ul className="mt-2 space-y-1">
        {models.map((model) => {
          const state = model.state === 'waiting' && settled ? 'stopped' : model.state;
          const reason = model.reason && REASONS.has(model.reason) ? model.reason : null;
          return (
            <li
              key={model.modelId}
              className="text-xs"
              style={state === 'failed' ? { color: 'var(--tier-warning-ink)' } : undefined}
              data-testid={`job-model-${model.modelId}`}
            >
              <span className="font-mono">{model.modelId}</span>
              {model.versionRange ? ` ${model.versionRange}` : ''}:{' '}
              {t(`templates:JOB.MODEL_STATE_${state.toUpperCase()}`, {
                version: model.version ?? '',
              })}
              {state === 'failed' && reason && (
                <span>
                  {' — '}
                  {t(`templates:JOB.MODEL_REASON_${reason.toUpperCase()}`)}
                </span>
              )}
              {(model.requiredBy?.length ?? 0) > 0 && (
                <span className="text-text-secondary">
                  {' · '}
                  {t('templates:IMPORT_PAGE.MODEL_REQUIRED_BY', {
                    resources: (model.requiredBy ?? []).join(', '),
                  })}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

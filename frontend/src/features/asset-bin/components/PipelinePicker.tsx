/**
 * PipelinePicker
 *
 * Renders the eligible-pipeline result set for the current bin selection:
 * favorites first (a client-side partition of the runnable result set using
 * Me-service favorites with itemType 'workflow' — never an independent
 * source), then the remaining eligible pipelines. Each entry shows
 * "runs on N of M". Pipelines compatible with zero assets are filtered
 * defensively (the server already guarantees this).
 */

import { useMemo } from 'react';
import { clsx } from 'clsx';
import { Star, Workflow } from 'lucide-react';
import { Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useFavoriteStatus } from '@/features/me/hooks/useFavoriteStatus';
import type { RunnablePipeline, RunnablePipelinesResponse } from '../types';

export interface PipelinePickerProps {
  data: RunnablePipelinesResponse | undefined;
  isLoading: boolean;
  isError: boolean;
  /** Currently selected environment (defaults handled by parent). */
  environmentId: string;
  onEnvironmentChange: (environmentId: string) => void;
  onSelectPipeline: (pipeline: RunnablePipeline) => void;
}

interface PipelineEntryProps {
  pipeline: RunnablePipeline;
  isFavorite: boolean;
  onSelect: () => void;
}

function PipelineEntry({ pipeline, isFavorite, onSelect }: PipelineEntryProps) {
  const { t } = useI18n(['assets']);
  return (
    <button
      type="button"
      onClick={onSelect}
      className={clsx(
        'w-full flex items-center gap-3 p-2.5 rounded-xl transition-all duration-200 text-left',
        'border bg-[var(--surface-bg)] border-border hover:bg-surface',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
    >
      <div className="w-8 h-8 rounded-lg shrink-0 flex items-center justify-center bg-surface">
        {isFavorite ? (
          <Star className="w-4 h-4 text-status-warning-text fill-current" />
        ) : (
          <Workflow className="w-4 h-4 text-text-secondary" />
        )}
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium truncate text-text">{pipeline.name}</p>
        <p className="text-xs truncate text-text-secondary">
          {t('BIN.RUNS_ON', {
            compatible: pipeline.compatibleSubjectKeys.length,
            total: pipeline.totalSubjects,
          })}
        </p>
      </div>
    </button>
  );
}

export function PipelinePicker({
  data,
  isLoading,
  isError,
  environmentId,
  onEnvironmentChange,
  onSelectPipeline,
}: PipelinePickerProps) {
  const { t } = useI18n(['assets']);

  // Defensive: a pipeline compatible with zero assets never appears.
  const eligible = useMemo(
    () => (data?.pipelines ?? []).filter((p) => p.compatibleSubjectKeys.length > 0),
    [data]
  );
  // Favorites are a partition over the runnable result set, looked up for those ids.
  const eligibleIds = useMemo(() => eligible.map((p) => p.pipelineId), [eligible]);
  const { favoriteIds } = useFavoriteStatus('workflow', eligibleIds);

  const { favoritePipelines, otherPipelines } = useMemo(() => {
    return {
      favoritePipelines: eligible.filter((p) => favoriteIds.has(p.pipelineId)),
      otherPipelines: eligible.filter((p) => !favoriteIds.has(p.pipelineId)),
    };
  }, [eligible, favoriteIds]);

  const environments = useMemo(
    () => (data?.environments ?? [environmentId]).map((id) => ({ id })),
    [data, environmentId]
  );

  if (isLoading) {
    return (
      <div className="flex items-center justify-center gap-2 py-8 text-text-secondary">
        <Spinner size="sm" />
        <span className="text-sm">{t('BIN.PIPELINE_PICKER.LOADING')}</span>
      </div>
    );
  }

  if (isError) {
    return (
      <p className="py-8 text-center text-sm text-status-error-text">
        {t('BIN.PIPELINE_PICKER.ERROR')}
      </p>
    );
  }

  const isEmpty = favoritePipelines.length === 0 && otherPipelines.length === 0;

  return (
    <div className="space-y-4">
      {/* Environment selector */}
      <Select
        label={t('BIN.ENVIRONMENT')}
        items={environments}
        selectedKey={environmentId}
        onSelectionChange={(key) => onEnvironmentChange(String(key))}
      >
        {(item) => (
          <SelectItem key={item.id} id={item.id} textValue={item.id}>
            {item.id}
          </SelectItem>
        )}
      </Select>

      {isEmpty ? (
        <p className="py-6 text-center text-sm text-text-secondary">
          {t('BIN.PIPELINE_PICKER.EMPTY')}
        </p>
      ) : (
        <>
          {favoritePipelines.length > 0 && (
            <div>
              <h4 className="text-[10px] uppercase tracking-wider font-medium mb-2 text-text-secondary">
                {t('BIN.PIPELINE_PICKER.FAVORITES')}
              </h4>
              <div className="space-y-2">
                {favoritePipelines.map((pipeline) => (
                  <PipelineEntry
                    key={pipeline.pipelineId}
                    pipeline={pipeline}
                    isFavorite
                    onSelect={() => onSelectPipeline(pipeline)}
                  />
                ))}
              </div>
            </div>
          )}

          {otherPipelines.length > 0 && (
            <div>
              <h4 className="text-[10px] uppercase tracking-wider font-medium mb-2 text-text-secondary">
                {t('BIN.PIPELINE_PICKER.ALL_PIPELINES')}
              </h4>
              <div className="space-y-2">
                {otherPipelines.map((pipeline) => (
                  <PipelineEntry
                    key={pipeline.pipelineId}
                    pipeline={pipeline}
                    isFavorite={false}
                    onSelect={() => onSelectPipeline(pipeline)}
                  />
                ))}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/**
 * RedriveDialog — re-drive a terminal execution.
 *
 * Presents the two re-drive modes as radio-cards (Resume disabled with a reason
 * when out-of-window / not resume-eligible), and — on Re-run — a definition
 * picker (as-ran vs current) with a diff warning and a succeeded-run caution.
 * All affordance logic lives in the framework-free `redriveDialogModel`; this
 * component only renders it and calls the resume/retry mutations. The server
 * re-validates every request.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Button, Dialog, Radio, RadioGroup } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useResumeExecution, useRetryExecution } from '../api/executions';
import type { Execution } from '../types';
import {
  redriveRadioCards,
  rerunOptions,
  type DefinitionChoice,
  type RedriveMode,
} from './redriveDialogModel';

interface RedriveDialogProps {
  execution: Execution | null;
  isOpen: boolean;
  onClose: () => void;
  /**
   * Called after a successful re-drive. `newExecutionId` is set for a Re-run
   * (a new linked execution) so a caller like the canvas can open it live;
   * for Resume the same execution continues (no new id).
   */
  onRedriven?: (mode: RedriveMode, newExecutionId?: string) => void;
}

export function RedriveDialog({ execution, isOpen, onClose, onRedriven }: RedriveDialogProps) {
  const { t } = useI18n('workflows');
  const resume = useResumeExecution();
  const retry = useRetryExecution();
  const [mode, setMode] = useState<RedriveMode>('rerun');
  const [definition, setDefinition] = useState<DefinitionChoice>('as_ran');
  const [error, setError] = useState<string | null>(null);
  // Snapshot "now" once at mount via a lazy initializer (allowed to be impure)
  // rather than reading the clock during render. The exact reference is not
  // sensitive — Resume eligibility is a 14-day window and the server re-checks.
  const [nowMs] = useState(() => Date.now());

  if (!execution) return null;

  // Age drives Resume eligibility (14-day SFN redrive window).
  const startedMs = new Date(execution.startTime).getTime();
  const ageMs = Number.isNaN(startedMs) ? 0 : Math.max(0, nowMs - startedMs);

  const cards = redriveRadioCards(execution.status, ageMs);
  const rerun = rerunOptions(execution.status, execution.pipelineVersion, undefined);

  const submitting = resume.isPending || retry.isPending;

  const handleConfirm = async () => {
    setError(null);
    try {
      if (mode === 'resume') {
        await resume.mutateAsync({ id: execution.executionId });
        onRedriven?.(mode);
      } else {
        const res = await retry.mutateAsync({
          id: execution.executionId,
          definition_choice: definition,
        });
        onRedriven?.(mode, res?.execution_id);
      }
      onClose();
    } catch (err) {
      logger.error('[RedriveDialog] re-drive failed', { error: err });
      setError(t('PIPELINES.EXECUTIONS.REDRIVE.ERROR'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={t('PIPELINES.EXECUTIONS.REDRIVE.TITLE')}
    >
      <div className="flex flex-col gap-4 p-1">
        <h2 className="text-lg font-semibold text-text">
          {t('PIPELINES.EXECUTIONS.REDRIVE.TITLE')}
        </h2>

        {/* Mode selection (8.4): Resume vs Re-run radio-cards. */}
        <RadioGroup
          aria-label={t('PIPELINES.EXECUTIONS.REDRIVE.TITLE')}
          value={mode}
          onChange={(v) => setMode(v as RedriveMode)}
          className="flex flex-col gap-2"
        >
          {cards.map((card) => (
            <Radio
              key={card.mode}
              value={card.mode}
              isDisabled={!card.enabled}
              className={clsx(
                surfaceClasses('raised', { rounded: 'lg' }),
                'flex items-start gap-3 p-3 data-[selected]:border-primary data-[disabled]:opacity-60'
              )}
            >
              <div className="flex flex-col">
                <span className="text-sm font-medium text-text">
                  {card.mode === 'resume'
                    ? t('PIPELINES.EXECUTIONS.REDRIVE.RESUME_LABEL')
                    : t('PIPELINES.EXECUTIONS.REDRIVE.RERUN_LABEL')}
                </span>
                <span className="text-xs text-text-secondary">{t(card.consequenceKey)}</span>
                {!card.enabled && card.disabledReasonKey && (
                  <span className="text-xs text-wf-status-error mt-0.5">
                    {t(card.disabledReasonKey)}
                  </span>
                )}
              </div>
            </Radio>
          ))}
        </RadioGroup>

        {/* Re-run definition picker (8.2/8.4) — as-ran vs current + warnings. */}
        {mode === 'rerun' && rerun.showDefinitionPicker && (
          <div className="flex flex-col gap-2">
            <RadioGroup
              aria-label={t('PIPELINES.EXECUTIONS.REDRIVE.DEFINITION_LABEL')}
              value={definition}
              onChange={(v) => setDefinition(v as DefinitionChoice)}
              className="flex gap-4"
            >
              <Radio value="as_ran" className="text-sm text-text">
                {t('PIPELINES.EXECUTIONS.REDRIVE.DEFINITION_AS_RAN')}
              </Radio>
              <Radio value="current" className="text-sm text-text">
                {t('PIPELINES.EXECUTIONS.REDRIVE.DEFINITION_CURRENT')}
              </Radio>
            </RadioGroup>
            {rerun.showDiffWarning && definition === 'current' && (
              <p className="text-xs text-wf-status-warning">
                {t('PIPELINES.EXECUTIONS.REDRIVE.DIFF_WARNING')}
              </p>
            )}
            {rerun.showSucceededCaution && (
              <p className="text-xs text-wf-status-warning">
                {t('PIPELINES.EXECUTIONS.REDRIVE.SUCCEEDED_CAUTION')}
              </p>
            )}
          </div>
        )}

        {error && <p className="text-sm text-wf-status-error">{error}</p>}

        <div className="flex justify-end gap-2 pt-2">
          <Button variant="secondary" onPress={onClose} isDisabled={submitting}>
            {t('PIPELINES.EXECUTIONS.REDRIVE.CANCEL')}
          </Button>
          <Button variant="primary" onPress={handleConfirm} isDisabled={submitting}>
            {submitting
              ? t('PIPELINES.EXECUTIONS.REDRIVE.SUBMITTING')
              : t('PIPELINES.EXECUTIONS.REDRIVE.CONFIRM')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

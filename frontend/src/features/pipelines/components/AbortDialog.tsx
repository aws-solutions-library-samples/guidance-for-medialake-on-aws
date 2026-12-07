/**
 * AbortDialog — confirm aborting a RUNNING execution.
 *
 * Abort is destructive-ish (stops an in-flight run), so it is gated behind an
 * explicit confirm. Calls the abort mutation (native SFN StopExecution); the
 * run transitions to `aborted` via the status-event path and updates live.
 */

import { useState } from 'react';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useAbortExecution } from '../api/executions';
import type { Execution } from '../types';

interface AbortDialogProps {
  execution: Execution | null;
  isOpen: boolean;
  onClose: () => void;
  onAborted?: () => void;
}

export function AbortDialog({ execution, isOpen, onClose, onAborted }: AbortDialogProps) {
  const { t } = useI18n('workflows');
  const abort = useAbortExecution();
  const [error, setError] = useState<string | null>(null);

  if (!execution) return null;

  const handleConfirm = async () => {
    setError(null);
    try {
      await abort.mutateAsync({ id: execution.executionId });
      onAborted?.();
      onClose();
    } catch (err) {
      logger.error('[AbortDialog] abort failed', { error: err });
      setError(t('PIPELINES.EXECUTIONS.ABORT.ERROR'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="sm"
      aria-label={t('PIPELINES.EXECUTIONS.ABORT.TITLE')}
    >
      <div className="flex flex-col gap-4 p-1">
        <h2 className="text-lg font-semibold text-text">{t('PIPELINES.EXECUTIONS.ABORT.TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('PIPELINES.EXECUTIONS.ABORT.BODY')}</p>
        {error && <p className="text-sm text-wf-status-error">{error}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="secondary" onPress={onClose} isDisabled={abort.isPending}>
            {t('PIPELINES.EXECUTIONS.ABORT.CANCEL')}
          </Button>
          <Button variant="danger" onPress={handleConfirm} isDisabled={abort.isPending}>
            {abort.isPending
              ? t('PIPELINES.EXECUTIONS.ABORT.SUBMITTING')
              : t('PIPELINES.EXECUTIONS.ABORT.CONFIRM')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

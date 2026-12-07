/**
 * PanelFooter and ErrorSummary — the sticky footer and the failed-Save summary
 * above it.
 */

import { AlertCircle } from 'lucide-react';
import { Button, StickyFooter } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export interface PanelFooterProps {
  unsaved: number;
  onRevert: () => void;
  onCancel: () => void;
  onSave: () => void;
  isBusy?: boolean;
}

export function PanelFooter({ unsaved, onRevert, onCancel, onSave, isBusy }: PanelFooterProps) {
  const { t } = useI18n('workflows');
  return (
    <StickyFooter
      start={
        unsaved > 0 ? (
          <Button variant="ghost" size="sm" onPress={onRevert} isDisabled={isBusy}>
            {t('NODE_PANEL.FOOTER.REVERT', { count: unsaved })}
          </Button>
        ) : undefined
      }
    >
      <Button variant="ghost" onPress={onCancel} isDisabled={isBusy}>
        {t('NODE_PANEL.FOOTER.CANCEL')}
      </Button>
      {/* Save is the filled, primary action only when there are changes to save; on a
          clean draft it is an outline button, so the footer says at a glance whether
          anything changed. It stays pressable: on a clean draft it still checks the
          step and lists what a stored configuration gets wrong. */}
      <Button variant={unsaved > 0 ? 'primary' : 'outline'} onPress={onSave} isDisabled={isBusy}>
        {t('NODE_PANEL.FOOTER.SAVE')}
      </Button>
    </StickyFooter>
  );
}

export interface SummaryProblem {
  /** The parameter to jump to; absent for a problem with no field (a server message). */
  name?: string;
  label?: string;
  message: string;
}

export interface ErrorSummaryProps {
  problems: readonly SummaryProblem[];
  onGoTo: (name: string) => void;
}

export function ErrorSummary({ problems, onGoTo }: ErrorSummaryProps) {
  const { t } = useI18n('workflows');
  if (problems.length === 0) return null;
  return (
    <div
      role="alert"
      className="mx-4 mb-2 rounded-lg border border-[var(--tier-danger-raw)] bg-[var(--field-box-bg)] px-3 py-2"
    >
      <p className="flex items-center gap-2 text-sm font-semibold text-danger">
        <AlertCircle className="h-4 w-4" aria-hidden="true" />
        {t('NODE_PANEL.ERRORS.SUMMARY_TITLE', { count: problems.length })}
      </p>
      <ul className="mt-1 flex flex-col gap-0.5 text-sm">
        {problems.map((problem, i) => (
          <li key={problem.name ?? `general-${i}`}>
            {problem.name ? (
              <Button
                variant="ghost"
                size="sm"
                className="h-auto px-1 py-0 text-left text-sm underline"
                aria-label={t('NODE_PANEL.ERRORS.GO_TO', { field: problem.label ?? problem.name })}
                onPress={() => onGoTo(problem.name!)}
              >
                {problem.label ? `${problem.label}: ` : ''}
                {problem.message}
              </Button>
            ) : (
              <span className="px-1 text-[var(--color-text)]">{problem.message}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

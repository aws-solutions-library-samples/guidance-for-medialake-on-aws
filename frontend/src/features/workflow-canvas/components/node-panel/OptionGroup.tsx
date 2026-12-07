/**
 * OptionGroup — one group of the Parameters tab: a card disclosure
 * with the title, the summary inside the trigger, and the status words and chips.
 */

import type { ReactNode } from 'react';
import { AccordionItem, StatusChip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export interface OptionGroupProps {
  id: string;
  title: string;
  /** Under the title: the changed values, or "Nothing to set". */
  summary?: string;
  /** Required parameters still empty in the group. */
  missing: number;
  /** The group holds an error. */
  hasError: boolean;
  children: ReactNode;
}

export function OptionGroup({ id, title, summary, missing, hasError, children }: OptionGroupProps) {
  const { t } = useI18n('workflows');
  const trailing =
    missing > 0 || hasError ? (
      <span className="flex items-center gap-1">
        {hasError && <StatusChip kind="error">{t('NODE_PANEL.CHIP.ERROR')}</StatusChip>}
        {missing > 0 && (
          <StatusChip kind="must-set">
            {t('NODE_PANEL.TABS.REQUIRED_NOT_SET', { count: missing })}
          </StatusChip>
        )}
      </span>
    ) : undefined;
  return (
    <AccordionItem
      id={id}
      title={title}
      summary={summary}
      trailing={trailing}
      hasProblem={hasError || missing > 0}
    >
      <div className="flex flex-col gap-2">{children}</div>
    </AccordionItem>
  );
}

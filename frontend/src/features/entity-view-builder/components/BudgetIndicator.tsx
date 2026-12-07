/**
 * The budget readout — the four forms, and nothing invented.
 *
 * The strings are the spine's, verbatim: `n / 20 sections · payload OK` while under,
 * `20 / 20 sections — at the recommended budget` exactly at it, `n / 20 sections — over
 * the recommended budget` above, and `Section budget reached (30). Remove or hide a
 * section to add another.` at the ceiling. The middot in the first and the em dashes in
 * the next two are part of the copy, not typography this component chose.
 *
 * ## Two facts, and only one of them is a refusal
 *
 * The section count can refuse an add. The payload estimate never refuses anything — it
 * warns at 1.5MB and the author decides. So the payload clause sits beside the count
 * rather than inside its sentence, and it changes colour without changing the verb.
 *
 * Crossing a threshold is announced politely (`role="status"`), which is the live-region
 * policy for a state the author caused. Nothing here polls or announces on scroll.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  MAX_SECTIONS,
  RECOMMENDED_SECTIONS,
  formatPayload,
  type BudgetState,
} from '../model/budget';

export function BudgetIndicator({ budget }: { budget: BudgetState }) {
  const { t } = useI18n('entities');

  /*
    The count clause. Only the OK form carries a payload clause of its own — the
    at-budget and over-budget forms end in their em-dash clause, and appending
    "· payload OK" to "— at the recommended budget" would read as one sentence saying
    two unrelated things. A payload WARNING is appended in every tier, because it is a
    fact the author needs regardless of how many sections they have.
  */
  const countClause =
    budget.tier === 'blocked'
      ? // The count as well as the ceiling: a definition loaded ABOVE the ceiling (an
        // import, or a hidden section un-hidden elsewhere) otherwise reads the same as
        // one sitting exactly on it, and the author cannot tell how far over they are.
        t('VIEW_BUILDER.BUDGET.BLOCKED', { count: budget.visibleCount, max: MAX_SECTIONS })
      : budget.tier === 'over'
        ? t('VIEW_BUILDER.BUDGET.OVER', {
            count: budget.visibleCount,
            budget: RECOMMENDED_SECTIONS,
          })
        : budget.tier === 'at'
          ? t('VIEW_BUILDER.BUDGET.AT', { budget: RECOMMENDED_SECTIONS })
          : t('VIEW_BUILDER.BUDGET.SECTIONS', {
              count: budget.visibleCount,
              budget: RECOMMENDED_SECTIONS,
            });

  return (
    <p
      /*
        `over` is an ADVISORY, so it is warning-toned, not error-toned. Only `blocked`
        gets the error token, because only `blocked` refuses anything — colouring 21
        sections the same red as the ceiling is exactly the "present 20 as a refusal"
        mistake `budget.ts` was written to avoid.
      */
      className={clsx(
        'font-mono text-[9.5px] font-bold tracking-tight',
        budget.tier === 'ok' || budget.tier === 'at'
          ? 'text-status-success-text'
          : budget.tier === 'over'
            ? 'text-status-warning-text'
            : 'text-status-error-text'
      )}
      // Polite, because the author caused the crossing and is looking elsewhere.
      role="status"
      data-testid="budget-indicator"
      data-budget-tier={budget.tier}
    >
      {countClause}
      {budget.payloadWarning ? (
        <span className="text-status-error-text" data-testid="budget-payload-warning">
          {' '}
          {t('VIEW_BUILDER.BUDGET.PAYLOAD_OVER', { size: formatPayload(budget.payloadBytes) })}
        </span>
      ) : budget.tier === 'ok' ? (
        <span data-testid="budget-payload-ok"> {t('VIEW_BUILDER.BUDGET.PAYLOAD_OK')}</span>
      ) : null}
    </p>
  );
}

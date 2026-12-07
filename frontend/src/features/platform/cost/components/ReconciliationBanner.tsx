/**
 * ReconciliationBanner — whether the number below can be believed.
 *
 * A cost total with no error bar invites more confidence than it deserves. Every
 * figure on this screen is computed from our own rate table applied to our own
 * usage records, which can be internally perfect and still disagree with the AWS
 * bill: a stale rate, a region override that never matched, a dimension nobody
 * priced. The reconciler checks that daily, and until this banner its verdict
 * existed only in a CloudWatch alarm and an SNS topic — so the people looking at
 * spend were the only ones who could not see whether it reconciled.
 *
 * ITS SCOPE IS NOT THE BREAKDOWN'S SCOPE, AND THAT IS STATED RATHER THAN IMPLIED.
 * The reconciler compares ACCOUNT-WIDE computed spend against the account's AWS
 * bill, because a bill is an account-level artifact — there is no per-tenant
 * invoice to reconcile against. The breakdown below is scoped to one tenant. In a
 * single-tenant deployment the two coincide; in a multi-tenant one they do not,
 * and a banner sitting above a tenant total silently looks like it vouches for
 * that total. So it says which scope it checked. Removing that line would
 * reintroduce exactly the false assurance this component exists to prevent.
 *
 * FOUR STATES, AND THEY ARE NOT DEGREES OF THE SAME THING:
 *
 * - `aligned` — checked, and within tolerance.
 * - `drift` — checked, and beyond tolerance in a direction that is actionable.
 * - `input_unavailable` — the reconciler ran but one side had no data, so there is
 *   no drift figure. Rendering this as "aligned" would claim an assurance nobody
 *   established.
 * - `no_data` — the reconciler has not run. NOT the same as a drift of zero, and
 *   deliberately styled as a warning rather than a success: an unverified total is
 *   the state most likely to be mistaken for a verified one.
 */

import { RefreshCw } from 'lucide-react';

import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import { Button, toast } from '@/shared/components/ui/primitives';
import { formatNumber, formatRelativeTime } from '@/shared/utils';

import { useRunCostReconciliation } from '../api';
import type { ReconciliationResponse } from '../types';

/** Tailwind classes per state. `no_data` warns; only `aligned` reassures. */
const TONE: Record<ReconciliationResponse['status'], string> = {
  aligned: 'border-success/40 bg-success/10',
  drift: 'border-danger/40 bg-danger/10',
  input_unavailable: 'border-warning/40 bg-warning/10',
  no_data: 'border-warning/40 bg-warning/10',
};

const HEADLINE_KEYS: Record<ReconciliationResponse['status'], string> = {
  aligned: 'COST.RECONCILIATION.ALIGNED',
  drift: 'COST.RECONCILIATION.DRIFT',
  input_unavailable: 'COST.RECONCILIATION.INPUT_UNAVAILABLE',
  no_data: 'COST.RECONCILIATION.NO_DATA',
};

export function ReconciliationBanner({
  reconciliation,
  isLoading,
}: {
  reconciliation?: ReconciliationResponse;
  isLoading: boolean;
}) {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const runReconciliation = useRunCostReconciliation();
  // Triggering a run spends money (one Cost Explorer request), so it is an
  // admin affordance — mirrored from the route's platform-admin requirement.
  const canRun = can('manage', 'Platform');

  const handleRun = () => {
    runReconciliation.mutate(undefined, {
      onSuccess: () => toast.success(t('COST.RECONCILIATION.RUN_STARTED')),
      onError: () => toast.error(t('COST.RECONCILIATION.RUN_FAILED')),
    });
  };

  const runButton = canRun ? (
    <Button
      variant="ghost"
      size="sm"
      onPress={handleRun}
      // Disabled while in flight: the run is asynchronous and each press bills
      // another Cost Explorer request, so a button that stayed live would invite
      // paying several times for the same answer.
      isDisabled={runReconciliation.isPending}
      // No aria-label: the button's own text is its accessible name, and it
      // already switches to "Running…" while pending. A static aria-label would
      // override that and keep announcing "Run now" during the run.
    >
      <RefreshCw
        className={`mr-1.5 h-3.5 w-3.5 ${runReconciliation.isPending ? 'animate-spin' : ''}`}
        aria-hidden="true"
      />
      {runReconciliation.isPending
        ? t('COST.RECONCILIATION.RUN_RUNNING')
        : t('COST.RECONCILIATION.RUN_NOW')}
    </Button>
  ) : null;

  if (isLoading) {
    return (
      <div className="rounded-lg border border-border bg-surface-bg p-3">
        <p className="text-sm text-text-secondary">{t('COST.RECONCILIATION.CHECKING')}</p>
      </div>
    );
  }

  // A failed read is itself unverified spend, so it takes the same warning
  // treatment rather than being silently omitted.
  const status = reconciliation?.status ?? 'no_data';
  const ratio = reconciliation?.driftRatio;

  return (
    <div className={`rounded-lg border p-3 ${TONE[status]}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm font-medium text-text">{t(HEADLINE_KEYS[status])}</p>
        <div className="flex items-center gap-2">
          {reconciliation?.lastRunAt ? (
            <p className="text-xs text-text-tertiary">
              {t('COST.RECONCILIATION.LAST_CHECKED', {
                when: formatRelativeTime(reconciliation.lastRunAt),
              })}
            </p>
          ) : null}
          {runButton}
        </div>
      </div>

      {status === 'drift' && ratio != null ? (
        <p className="mt-1 text-sm text-text">
          {t('COST.RECONCILIATION.DRIFT_DETAIL', {
            // A percentage, signed, so the DIRECTION is readable: computing more
            // than the bill and computing less are different defects with
            // different causes.
            percent: formatNumber(ratio * 100, { maximumFractionDigits: 2 }),
          })}
        </p>
      ) : null}

      {status === 'no_data' && reconciliation?.reason ? (
        <p className="mt-1 text-xs text-text-secondary">{reconciliation.reason}</p>
      ) : null}

      {status === 'input_unavailable' ? (
        <p className="mt-1 text-sm text-text">{t('COST.RECONCILIATION.INPUT_DETAIL')}</p>
      ) : null}

      {/* Which total was actually checked. The reconciler works account-wide
          because an AWS bill is an account-level artifact, while the breakdown
          below is one tenant's — so without this line the banner would look like
          it vouches for a number it never examined. */}
      <p className="mt-2 text-xs text-text-tertiary">{t('COST.RECONCILIATION.SCOPE_NOTE')}</p>
    </div>
  );
}

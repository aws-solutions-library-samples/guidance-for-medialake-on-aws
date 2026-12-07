/**
 * The model × location matrix.
 *
 * One row per installed self-hosted model and one column per location. A cell lists each live
 * Deployment there: driver, image key (the serving runtime), version, role, status, and its
 * cost basis in that location's region: the hourly rate while one instance runs, one
 * instance for a month, and bundle plus image storage per month. The footer sums each
 * location. The endpoint scales to zero, so a month of one instance is a ceiling per
 * instance, not a bill. A part the Price List or ECR could not price shows as unpriced and
 * makes that location's total unpriced too, so a partial sum never reads as a total.
 */

import { Badge, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useModelLocationMatrix } from '../api';
import type { RuntimeMatrixCell } from '../types';

/** A dollar amount, or null for a part with no price (absent, null or not a number). */
const usd = (n: number | null | undefined, digits = 2): string | null =>
  typeof n === 'number' && Number.isFinite(n) ? `$${n.toFixed(digits)}` : null;

const variant = (s: string): 'success' | 'warning' | 'danger' | 'default' =>
  s === 'ready' ? 'success' : s === 'failed' || s === 'cleanup_pending' ? 'danger' : 'warning';

function Cell({ cell }: { cell: RuntimeMatrixCell }) {
  const { t } = useI18n('workflows');
  const unpriced = t('AI_MODELS.MATRIX.UNPRICED');
  return (
    <div className="space-y-0.5" data-testid="matrix-cell">
      <div className="flex flex-wrap items-center gap-1">
        <Badge variant={variant(cell.status)}>
          {t(`AI_MODELS.MATRIX.STATUS_${cell.status.toUpperCase()}`, {
            defaultValue:
              cell.status.charAt(0).toUpperCase() + cell.status.slice(1).replace(/_/g, ' '),
          })}
        </Badge>
        <span className="font-mono">{cell.version ?? '-'}</span>
        {cell.role !== 'active' && (
          <span className="text-[var(--color-text-secondary)]">{cell.role}</span>
        )}
      </div>
      <div className="text-[var(--color-text-secondary)]">
        {t(`AI_MODELS.MATRIX.DRIVER_${cell.driver.toUpperCase().replace(/-/g, '_')}`, {
          defaultValue: cell.driver,
        })}{' '}
        <span className="font-mono">· {cell.imageKey}</span>
      </div>
      {cell.instanceType && <div className="font-mono">{cell.instanceType}</div>}
      <div data-testid="matrix-cell-cost">
        {t('AI_MODELS.MATRIX.COST', {
          hour: usd(cell.runtimePerHourUsd, 4) ?? unpriced,
          month: usd(cell.oneInstanceMonthUsd) ?? unpriced,
          storage: usd(cell.storagePerMonthUsd) ?? unpriced,
        })}
      </div>
    </div>
  );
}

export function RuntimeMatrix() {
  const { t } = useI18n(['workflows', 'common']);
  const { data, isLoading, error } = useModelLocationMatrix();
  if (isLoading) return <Spinner />;
  if (error || !data)
    return <p className="text-sm text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>;
  const locations = data.locations.filter((l) => l.status !== 'decommissioned');
  const unpriced = t('AI_MODELS.MATRIX.UNPRICED');

  return (
    <section className="space-y-2" data-testid="runtime-matrix">
      <h3 className="text-sm font-medium">{t('AI_MODELS.MATRIX.TITLE')}</h3>
      <p className="text-xs text-[var(--color-text-secondary)]">{t('AI_MODELS.MATRIX.INTRO')}</p>
      {data.rows.length === 0 ? (
        <p className="text-sm text-[var(--color-text-secondary)]">{t('AI_MODELS.MATRIX.EMPTY')}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs" data-testid="matrix-table">
            <thead>
              <tr className="text-left text-[var(--color-text-secondary)]">
                <th className="p-1">{t('AI_MODELS.MATRIX.COL_MODEL')}</th>
                {locations.map((l) => (
                  <th key={l.locationId} className="p-1 font-mono">
                    {l.locationId}
                    {l.region ? ` · ${l.region}` : ''}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((row) => (
                <tr
                  key={row.installationId}
                  className="border-t border-[var(--color-border)] align-top"
                  data-testid="matrix-row"
                >
                  <td className="p-1">
                    <div className="font-medium">{row.displayName ?? row.displaySlug}</div>
                    <div className="font-mono text-[var(--color-text-secondary)]">
                      {row.displaySlug}
                    </div>
                  </td>
                  {locations.map((l) => {
                    const cells = row.cells.filter((c) => c.locationId === l.locationId);
                    return (
                      <td key={l.locationId} className="space-y-2 p-1">
                        {cells.length === 0 ? (
                          <span className="text-[var(--color-text-secondary)]">-</span>
                        ) : (
                          cells.map((c) => <Cell key={c.deploymentId} cell={c} />)
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className="border-t border-[var(--color-border)]" data-testid="matrix-totals">
                <td className="p-1 font-medium">{t('AI_MODELS.MATRIX.TOTAL')}</td>
                {locations.map((l) => {
                  const total = data.locationTotals[l.locationId];
                  return (
                    <td key={l.locationId} className="p-1" data-testid="matrix-total">
                      {total
                        ? t('AI_MODELS.MATRIX.TOTAL_COST', {
                            month: usd(total.oneInstanceMonthUsd) ?? unpriced,
                            storage: usd(total.storagePerMonthUsd) ?? unpriced,
                          })
                        : '-'}
                    </td>
                  );
                })}
              </tr>
            </tfoot>
          </table>
        </div>
      )}
    </section>
  );
}

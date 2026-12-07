/**
 * LaneCompareView — the A/B view of two lane versions, aligned by time.
 *
 * Two producers (a Pegasus pipeline and a transcript pipeline) never share segment ids,
 * so an id diff of their versions reads as "everything replaced". This shows what a
 * reviewer choosing between them needs instead: how many segments line up, how far the
 * boundaries drift, and — per lane field — how often the two agree.
 */

import { memo } from 'react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';

import { useLaneCompare, type LaneRef } from '../../../api/segments';
import { humanizeFieldKey } from './segment-model';

export interface LaneCompareViewProps {
  assetId: string;
  a: LaneRef;
  b: LaneRef;
  /** Short names for the two sides (producer label, lane name). */
  aName: string;
  bName: string;
}

export const LaneCompareView = memo(function LaneCompareView({
  assetId,
  a,
  b,
  aName,
  bName,
}: LaneCompareViewProps) {
  const { t } = useI18n(['assets']);
  const compare = useLaneCompare(assetId, a, b);

  if (compare.isLoading) {
    return (
      <div className="flex justify-center py-3">
        <Spinner size="sm" label={t('APP.LOADING')} />
      </div>
    );
  }
  if (compare.isError || !compare.data) {
    return (
      <p className="text-[11px] text-danger" data-testid="lane-compare-error">
        {t('DETAIL.SHELL.SEGMENTS.COMPARE_ERROR')}
      </p>
    );
  }

  const { summary, fields } = compare.data;
  const fieldRows = Object.entries(fields)
    .map(([name, c]) => ({ name, ...c, both: c.both ?? 0, compared: c.agree + c.differ }))
    .sort((x, y) => y.compared - x.compared || x.name.localeCompare(y.name));
  // A pair where only ONE side filled a field. `onlyA` = filled by A only, i.e. missing
  // from B. Shown only when some field is missing somewhere: two columns of zeros read as
  // "nothing here" next to percentages, which is what made the table hard to read.
  const showMissing = fieldRows.some((row) => row.onlyA > 0 || row.onlyB > 0);

  return (
    <div className="flex flex-col gap-2" data-testid="lane-compare-view">
      <p className="text-[10px] font-medium text-text-secondary">
        {t('DETAIL.SHELL.SEGMENTS.COMPARE_SEGMENTS')}
      </p>
      <dl className="grid grid-cols-3 gap-2 text-center">
        {(
          [
            ['COMPARE_MATCHED', summary.matched, ''],
            ['COMPARE_ONLY', summary.onlyA, aName],
            ['COMPARE_ONLY', summary.onlyB, bName],
          ] as const
        ).map(([key, value, name], index) => (
          <div key={index} className="min-w-0 rounded-md bg-surface/60 px-2 py-1.5">
            <dt className="text-[9px] uppercase tracking-wide text-text-tertiary">
              {t(`DETAIL.SHELL.SEGMENTS.${key}`)}
              {name ? (
                <span className="block truncate normal-case tracking-normal" title={name}>
                  {name}
                </span>
              ) : (
                <span className="block" aria-hidden="true">
                  &nbsp;
                </span>
              )}
            </dt>
            <dd className="font-mono text-[13px] font-bold text-text">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-[10px] text-text-tertiary" data-testid="lane-compare-summary">
        {t('DETAIL.SHELL.SEGMENTS.COMPARE_SUMMARY', {
          rowsA: summary.rowsA,
          rowsB: summary.rowsB,
          iou: summary.meanIou ?? '—',
          drift: summary.meanBoundaryDriftSeconds ?? '—',
        })}
      </p>

      {fieldRows.length > 0 && summary.matched > 0 ? (
        <>
          <h4 className="mt-1 text-[11px] font-semibold text-text">
            {t('DETAIL.SHELL.SEGMENTS.COMPARE_FIELDS', { count: summary.matched })}
          </h4>
          <p className="text-[10px] text-text-tertiary" data-testid="lane-compare-legend">
            {t(
              showMissing
                ? 'DETAIL.SHELL.SEGMENTS.COMPARE_LEGEND'
                : 'DETAIL.SHELL.SEGMENTS.COMPARE_LEGEND_ALL_FILLED'
            )}
          </p>
          <table className="w-full text-[10px]" data-testid="lane-compare-fields">
            <caption className="sr-only">
              {t('DETAIL.SHELL.SEGMENTS.COMPARE_FIELDS', { count: summary.matched })}
            </caption>
            <thead>
              <tr className="text-left text-text-tertiary">
                <th scope="col" className="py-0.5 font-medium">
                  {t('DETAIL.SHELL.SEGMENTS.COMPARE_FIELD')}
                </th>
                <th scope="col" className="py-0.5 text-right font-medium">
                  {t('DETAIL.SHELL.SEGMENTS.COMPARE_AGREE')}
                </th>
                {showMissing ? (
                  <>
                    <th scope="col" className="py-0.5 text-right font-medium">
                      {t('DETAIL.SHELL.SEGMENTS.COMPARE_MISSING_FROM', { name: bName })}
                    </th>
                    <th scope="col" className="py-0.5 text-right font-medium">
                      {t('DETAIL.SHELL.SEGMENTS.COMPARE_MISSING_FROM', { name: aName })}
                    </th>
                  </>
                ) : null}
              </tr>
            </thead>
            <tbody>
              {fieldRows.map((row) => (
                <tr key={row.name} className="border-t border-border/60">
                  <th scope="row" className="py-0.5 text-left font-normal text-text">
                    {humanizeFieldKey(row.name)}
                  </th>
                  <td
                    className={clsx(
                      'whitespace-nowrap py-0.5 text-right font-mono',
                      row.compared === 0
                        ? 'text-text-tertiary'
                        : row.differ === 0
                          ? 'text-success'
                          : 'text-warning'
                    )}
                  >
                    {row.compared === 0
                      ? row.both
                        ? t('DETAIL.SHELL.SEGMENTS.COMPARE_PROSE', { count: row.both })
                        : '—'
                      : t('DETAIL.SHELL.SEGMENTS.COMPARE_SAME_OF', {
                          same: row.agree,
                          of: row.compared,
                        })}
                  </td>
                  {showMissing ? (
                    <>
                      <td className="py-0.5 text-right font-mono text-text-secondary">
                        {row.onlyA || '—'}
                      </td>
                      <td className="py-0.5 text-right font-mono text-text-secondary">
                        {row.onlyB || '—'}
                      </td>
                    </>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ) : null}
    </div>
  );
});

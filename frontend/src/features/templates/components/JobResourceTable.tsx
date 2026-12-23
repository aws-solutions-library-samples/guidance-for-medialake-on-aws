/**
 * The per-resource rows of a job, in creation order.
 *
 * Two accessibility decisions carry the weight here:
 *
 * - **A failed resource's error detail is a sub-row programmatically associated with
 *   its own row**, via `aria-describedby` — not a toast. A toast is gone before the
 *   user reaches the row it described, and on a hundred-resource import there would be
 *   a hundred of them.
 * - **The ordinal is mono and tabular**, because it is a position rather than a
 *   quantity, and a proportional digit column stops scanning as a column.
 *
 * The error sub-row leads with an *explanation* rather than the code, via
 * `config/errorCodes`. The code and the failing service's message stay — they are the
 * specifics and the support handle — but neither of them answers "what do I do", which
 * is the only question a user reads this row to ask.
 *
 * Rows arrive in creation order from the server's frozen plan. This component does not
 * sort them: the order *is* the commitment the preview made (UJ-1 step 4), so a client
 * re-sort would silently contradict what the user agreed to.
 */
import { Fragment } from 'react';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';

import { JobStatusPill } from './JobStatusPill';
import { EmptyCell } from './CatalogBadges';
import { errorCodeExplanationKey } from '../config/errorCodes';
import type { JobResourceRow, PlannedResource } from '../types';

/** Rollback outcomes after which the resource no longer exists. */
const REMOVED_BY_ROLLBACK = new Set(['deleted', 'superseded']);

export interface JobResourceTableProps {
  rows: JobResourceRow[];
  /**
   * The frozen plan's own description of each resource, joined by logical id.
   *
   * Optional because the rollback confirmation renders rows without it. Where it IS
   * available it is the difference between a useful table and an empty one: on a
   * *preview* every row is `pending` with no runtime id, so the outcome columns are
   * four dashes and the thing the user is being asked to agree to — what gets created,
   * where, at which version, in what order — was not on screen at all.
   */
  plan?: PlannedResource[];
}

export function JobResourceTable({ rows, plan }: JobResourceTableProps) {
  const { t } = useI18n();

  const planned = new Map((plan ?? []).map((entry) => [entry.resourceLogicalId, entry]));
  // Only when the plan actually describes these rows. A half-populated plan column set
  // is worse than none: it reads as "this resource has no destination".
  const showPlan = rows.length > 0 && rows.every((row) => planned.has(row.resourceLogicalId));

  if (rows.length === 0) {
    return <p className="text-text-secondary text-sm">{t('templates:JOB.NO_RESOURCES')}</p>;
  }

  return (
    <section className={surfaceClasses('card')}>
      <table className="w-full text-sm">
        <caption className="sr-only">{t('templates:JOB.RESOURCES_CAPTION')}</caption>
        <thead className="text-text-secondary text-[11px] font-semibold tracking-wide uppercase">
          <tr>
            <th scope="col" className="px-3 py-2 text-right">
              {t('templates:JOB.COLUMNS.ORDINAL')}
            </th>
            <th scope="col" className="px-3 py-2 text-left">
              {t('templates:JOB.COLUMNS.RESOURCE')}
            </th>
            {showPlan && (
              <>
                <th scope="col" className="px-3 py-2 text-left">
                  {t('templates:JOB.COLUMNS.DESTINATION')}
                </th>
                <th scope="col" className="px-3 py-2 text-left">
                  {t('templates:JOB.COLUMNS.PLANNED_VERSION')}
                </th>
                <th scope="col" className="px-3 py-2 text-right">
                  {t('templates:JOB.COLUMNS.ORDER')}
                </th>
              </>
            )}
            <th scope="col" className="px-3 py-2 text-left">
              {t('templates:JOB.COLUMNS.STATUS')}
            </th>
            <th scope="col" className="px-3 py-2 text-left">
              {t('templates:JOB.COLUMNS.RUNTIME_ID')}
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => {
            const errorId = `job-resource-error-${row.resourceLogicalId}`;
            const hasError = Boolean(row.errorMessage || row.errorCode);
            // A rollback removed the resource, so the catalog's advice ("retry to turn
            // it on") no longer applies. The code and message stay as the record.
            const removed = REMOVED_BY_ROLLBACK.has(row.rollbackStatus);
            const explanationKey = removed ? null : errorCodeExplanationKey(row.errorCode);
            const detail = planned.get(row.resourceLogicalId);
            return (
              // The row and its error sub-row are one logical row, so the key belongs
              // on the pair. Keying the inner `<tr>`s instead leaves the mapped child
              // itself unkeyed, which is what React was warning about.
              <Fragment key={row.resourceLogicalId}>
                <tr
                  // The sub-row below is the row's description, so a screen reader
                  // reaching this row hears why it failed without hunting for it.
                  aria-describedby={hasError ? errorId : undefined}
                >
                  <td className="px-3 py-2 text-right font-mono tabular-nums">{index + 1}</td>
                  <td className="px-3 py-2 font-mono text-xs">
                    {row.resourceLogicalId}
                    {/* What it is, in the destination's own vocabulary. Beside the id
                        rather than in its own column: `kind` and `destination` answer
                        one question between them and two columns would separate them. */}
                    {detail?.kind && (
                      <span className="text-text-secondary ml-2 font-sans">{detail.kind}</span>
                    )}
                    {/* A dependency is why this row is where it is in the order. */}
                    {(detail?.dependsOn?.length ?? 0) > 0 && (
                      <span className="text-text-secondary mt-0.5 block font-sans text-[11px]">
                        {t('templates:JOB.DEPENDS_ON', {
                          resources: (detail?.dependsOn ?? []).join(', '),
                        })}
                      </span>
                    )}
                  </td>
                  {showPlan && (
                    <>
                      <td className="px-3 py-2 text-xs">
                        {detail?.destination}
                        {/* The create route this will call. Only when the destination
                            has more than one, which is where mis-routing happens —
                            a schema filed as the wrong type is accepted with a 201. */}
                        {detail?.variant && (
                          <span className="text-text-secondary ml-1 font-mono">
                            {detail.variant}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2 font-mono text-xs tabular-nums">
                        {detail?.resolvedVersion ?? <EmptyCell />}
                        {/* The range the manifest asked for, when it is not the exact
                            version — the pin is the promise, and showing only
                            the resolution hides that a range was ever involved. */}
                        {detail?.declaredVersionRange &&
                          detail.declaredVersionRange !== detail.resolvedVersion && (
                            <span className="text-text-secondary ml-1">
                              {t('templates:JOB.FROM_RANGE', {
                                range: detail.declaredVersionRange,
                              })}
                            </span>
                          )}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">
                        {typeof detail?.level === 'number' ? detail.level + 1 : <EmptyCell />}
                      </td>
                    </>
                  )}
                  <td className="px-3 py-2">
                    <JobStatusPill
                      state={row.status}
                      level="resource"
                      rollbackStatus={row.rollbackStatus}
                      updateStatus={row.updateStatus}
                    />
                    {row.possiblyCreated && (
                      <span
                        className="ml-2 text-[11px]"
                        style={{ color: 'var(--tier-warning-ink)' }}
                      >
                        {t('templates:JOB.POSSIBLY_CREATED')}
                      </span>
                    )}
                    {/* An outcome that succeeded and still needs explaining — "the
                        target version changes nothing here", "kept this tenant's
                        version". Beside the pill rather than in the error sub-row,
                        because it is not an error and must not be tinted as one. */}
                    {row.note && !hasError && (
                      <span className="text-text-secondary mt-0.5 block text-[11px]">
                        {row.note}
                      </span>
                    )}
                    {/* Held off until a self-hosted model is ready; the job turns it
                        on itself once the model installs. */}
                    {(row.waitingForModels?.length ?? 0) > 0 && (
                      <span
                        className="text-text-secondary mt-0.5 block text-[11px]"
                        data-testid="job-row-waiting-for-models"
                      >
                        {t('templates:JOB.WAITING_FOR_MODELS', {
                          models: (row.waitingForModels ?? []).join(', '),
                        })}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 font-mono text-xs">
                    {row.runtimeResourceId ?? (
                      <>
                        <span aria-hidden="true">—</span>
                        <span className="sr-only">{t('templates:JOB.NO_RUNTIME_ID')}</span>
                      </>
                    )}
                  </td>
                </tr>
                {hasError && (
                  <tr>
                    {/* Spans the row it belongs to rather than floating beside it. */}
                    <td />
                    <td colSpan={showPlan ? 6 : 3} className="px-3 pb-2">
                      <div id={errorId} className="text-xs">
                        {/*
                          What went wrong, in words, first. The code and the failing
                          service's own message are both true and neither says what to
                          do — so the catalog's sentence leads and they follow as the
                          supporting detail.

                          When the catalog has no entry (a code from a newer
                          deployment, or one this feature does not own) the row falls
                          back to exactly what it rendered before: the code and the
                          message. Nothing is swallowed — the code is the only handle
                          support has.
                        */}
                        {explanationKey && (
                          <p style={{ color: 'var(--tier-danger-ink)' }}>{t(explanationKey)}</p>
                        )}
                        <p
                          className={
                            explanationKey
                              ? 'text-text-secondary mt-0.5'
                              : removed
                                ? 'text-text-secondary'
                                : undefined
                          }
                          style={
                            explanationKey || removed
                              ? undefined
                              : { color: 'var(--tier-danger-ink)' }
                          }
                        >
                          {row.errorMessage}
                          {row.errorCode && row.errorMessage ? ' · ' : ''}
                          {row.errorCode && <span className="font-mono">{row.errorCode}</span>}
                        </p>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

/**
 * Index state and budget for one block.
 *
 * Per flagged field: the typed path it holds in the content-index mapping the schema service
 * generates, its flags and when it was first published. Beside it, the reconcile state of the
 * tenant's index for the block's family (`active` means the index has taken the published
 * mappings; `pending-schemas` means it is still catching up). The budget is the fields this
 * block's partition maps into that family against the limit past which a publish is refused
 * (`SCHEMA-067`).
 *
 * Each field also shows whether its path is in the tenant index yet, from the indexes
 * service's own reconcile record: applied, pending (flag on, mapping or backfill not finished)
 * or failed, with the reason the reconcile recorded. The screen re-reads while any field is
 * pending and stops once all are settled. A caller without `search:read` sees no field state.
 */

import { useI18n } from '@/i18n';
import { Chip, Meter, Spinner, Surface } from '@/shared/components/ui/primitives';

import {
  schemaErrorMessage,
  useBlockIndexState,
  useContentIndexStates,
  useFieldIndexStates,
} from '../api';
import { INDEX_FLAGS, type PathReadinessState } from '../types';

interface IndexStatePanelProps {
  blockId: string;
  /** Holds `search:read`, which the index listing needs. */
  canReadIndexes: boolean;
}

const STATE_VARIANT: Record<string, 'success' | 'warning' | 'danger' | 'default'> = {
  active: 'success',
  'pending-schemas': 'warning',
  provisioning: 'warning',
  'refused-capacity': 'danger',
  tombstoned: 'default',
};

const FIELD_STATE_VARIANT: Record<PathReadinessState, 'success' | 'warning' | 'danger'> = {
  applied: 'success',
  pending: 'warning',
  failed: 'danger',
};

export function IndexStatePanel({ blockId, canReadIndexes }: IndexStatePanelProps) {
  const { t } = useI18n(['schema', 'common']);
  const state = useBlockIndexState(blockId);
  const indexes = useContentIndexStates(canReadIndexes);
  const fields = useFieldIndexStates(state.data, canReadIndexes);

  if (state.isLoading) return <Spinner size="sm" />;
  if (!state.data) {
    return (
      <p className="text-sm text-danger" role="alert">
        {schemaErrorMessage(state.error, t('INDEX.LOAD_ERROR'))}
      </p>
    );
  }

  const { family, budget, flaggedPaths, introducedAt, namespace } = state.data;
  if (!family) {
    return <p className="text-sm text-text-secondary">{t('INDEX.NO_DOCUMENT')}</p>;
  }
  const indexState = indexes.data?.[family];
  const paths = Object.entries(flaggedPaths);
  const percent = budget && budget.limit > 0 ? Math.round((budget.used / budget.limit) * 100) : 0;

  return (
    <div className="space-y-4">
      <Surface variant="card" className="space-y-2 p-4">
        <section aria-label={t('INDEX.BUDGET_TITLE')} className="space-y-2">
          <h3 className="text-sm font-semibold text-text">{t('INDEX.BUDGET_TITLE')}</h3>
          <p className="text-xs text-text-secondary">
            {t('INDEX.BUDGET_HINT', { family: t(`INDEX.FAMILY_${family.toUpperCase()}`) })}
          </p>
          {budget && (
            <>
              <Meter
                label={t('INDEX.BUDGET_LABEL')}
                value={budget.used}
                maxValue={budget.limit}
                valueLabel={t('INDEX.BUDGET_VALUE', { used: budget.used, limit: budget.limit })}
              />
              {percent >= 90 && (
                <p className="text-xs text-warning">{t('INDEX.BUDGET_NEAR_LIMIT')}</p>
              )}
            </>
          )}
        </section>
      </Surface>

      <Surface variant="card" className="space-y-3 p-4">
        <section aria-label={t('INDEX.PATHS_TITLE')} className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-text">{t('INDEX.PATHS_TITLE')}</h3>
            <span className="flex items-center gap-2 text-xs text-text-secondary">
              {t('INDEX.FAMILY_STATE')}
              {canReadIndexes && indexState ? (
                <Chip size="sm" variant={STATE_VARIANT[indexState] ?? 'default'}>
                  {t(`INDEX.STATE_${indexState.toUpperCase().replace(/-/g, '_')}`, {
                    defaultValue: indexState,
                  })}
                </Chip>
              ) : (
                <span>{t('INDEX.STATE_UNKNOWN')}</span>
              )}
            </span>
          </div>
          <p className="text-xs text-text-secondary">{t('INDEX.PATHS_HINT')}</p>
          {paths.length === 0 ? (
            <p className="text-xs text-text-secondary">{t('INDEX.NO_PATHS')}</p>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-text-secondary">
                  <th className="py-1 font-medium">{t('INDEX.PATH')}</th>
                  <th className="py-1 font-medium">{t('INDEX.FLAGS')}</th>
                  <th className="py-1 font-medium">{t('INDEX.FIELD_STATE')}</th>
                  <th className="py-1 font-medium">{t('INDEX.MAPPED_SINCE')}</th>
                </tr>
              </thead>
              <tbody>
                {paths.map(([path, entry]) => {
                  const name = path.slice(namespace.length + 1);
                  const since = introducedAt[name];
                  const fieldState = fields.states?.[path];
                  return (
                    <tr key={path} className="border-t border-border">
                      <td className="py-1">
                        <span className="font-mono text-xs text-text">{path}</span>
                        <span className="ml-2 text-xs text-text-secondary">{entry.type}</span>
                      </td>
                      <td className="py-1">
                        <div className="flex gap-1">
                          {INDEX_FLAGS.filter((flag) => entry[flag]).map((flag) => (
                            <Chip key={flag} size="sm" variant="soft">
                              {t(`SETTINGS.FLAG_${flag.toUpperCase()}`)}
                            </Chip>
                          ))}
                        </div>
                      </td>
                      <td className="py-1" aria-live="polite">
                        {fieldState ? (
                          <div className="space-y-1">
                            <Chip size="sm" variant={FIELD_STATE_VARIANT[fieldState.state]}>
                              {t(`INDEX.FIELD_${fieldState.state.toUpperCase()}`)}
                            </Chip>
                            {fieldState.state === 'failed' && (
                              <p className="text-xs text-danger">
                                {fieldState.reason
                                  ? t('INDEX.FIELD_FAILED_REASON', { reason: fieldState.reason })
                                  : t('INDEX.FIELD_FAILED_NO_REASON')}
                              </p>
                            )}
                          </div>
                        ) : (
                          <span className="text-xs text-text-secondary">
                            {t('INDEX.STATE_UNKNOWN')}
                          </span>
                        )}
                      </td>
                      <td className="py-1 text-xs text-text-secondary">
                        {since ? new Date(since).toLocaleString() : t('INDEX.NOT_YET')}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {fields.isPolling && (
            <p className="flex items-center gap-2 text-xs text-text-secondary" role="status">
              <Spinner size="sm" />
              {t('INDEX.REFRESHING')}
            </p>
          )}
        </section>
      </Surface>
    </div>
  );
}

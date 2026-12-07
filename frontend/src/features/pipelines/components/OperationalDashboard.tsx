/**
 * OperationalDashboard — Minimal fleet health overview.
 *
 * Displays stub operational metrics for pipeline fleet health.
 */

import { Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export function OperationalDashboard() {
  const { t } = useI18n('workflows');

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold text-text">{t('PIPELINES.OBSERVABILITY.TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('PIPELINES.OBSERVABILITY.DESCRIPTION')}</p>
      </div>

      <div className="grid grid-cols-3 gap-4">
        <Surface variant="card">
          <Surface.Body>
            <p className="text-sm text-text-secondary">
              {t('PIPELINES.OBSERVABILITY.FLEET_HEALTH')}
            </p>
            <p className="text-2xl font-bold text-success">100%</p>
          </Surface.Body>
        </Surface>

        <Surface variant="card">
          <Surface.Body>
            <p className="text-sm text-text-secondary">
              {t('PIPELINES.OBSERVABILITY.SUCCESS_RATE')}
            </p>
            <p className="text-2xl font-bold text-text">—</p>
          </Surface.Body>
        </Surface>

        <Surface variant="card">
          <Surface.Body>
            <p className="text-sm text-text-secondary">
              {t('PIPELINES.OBSERVABILITY.ERROR_TRENDS')}
            </p>
            <p className="text-2xl font-bold text-text">—</p>
          </Surface.Body>
        </Surface>
      </div>

      <Surface variant="card">
        <Surface.Body>
          <p className="text-sm text-text-secondary text-center py-8">
            {t('PIPELINES.OBSERVABILITY.NO_DATA')}
          </p>
        </Surface.Body>
      </Surface>
    </div>
  );
}

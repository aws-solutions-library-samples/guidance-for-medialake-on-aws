/**
 * PipelineHealthBadge — per-pipeline health indicator.
 *
 * Projects a 0–100 health score onto the canonical band vocabulary, so a pipeline's
 * badge reads with the same words as a connector's, a satellite's or a platform
 * service's. The score itself stays on the badge's accessible label — the band says
 * how bad, the number says how bad precisely, and collapsing the two would lose the
 * only thing the score is good for.
 *
 * Note the score is never `unknown`: a pipeline with no executions still scores. If
 * that changes, the absent case must map to `unknown` rather than to the bottom of
 * the range, because no data is not the same as a bad result.
 */

import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { bandLabelKey, type HealthBand } from '@/shared/types/health';

interface PipelineHealthBadgeProps {
  score: number;
}

/** Score thresholds unchanged; only the words they resolve to have changed. */
function bandForScore(score: number): HealthBand {
  if (score >= 80) return 'healthy';
  if (score >= 50) return 'degraded';
  return 'error';
}

const BAND_VARIANTS: Record<HealthBand, 'success' | 'warning' | 'danger' | 'default'> = {
  healthy: 'success',
  unknown: 'default',
  degraded: 'warning',
  error: 'danger',
};

export function PipelineHealthBadge({ score }: PipelineHealthBadgeProps) {
  const { t } = useI18n(['workflows', 'common']);
  const band = bandForScore(score);

  return (
    <Badge variant={BAND_VARIANTS[band]} aria-label={t('PIPELINES.HEALTH.SCORE', { score })}>
      {t(`common:HEALTH.BAND.${bandLabelKey(band)}`)}
    </Badge>
  );
}

/**
 * BandBadge — a health band rendered as a labelled, coloured chip.
 *
 * Colour plus a word, never colour alone: roughly one in twelve men has a red/green
 * deficiency, and `degraded` versus `error` is exactly the distinction that would
 * collapse for them. The band name comes from the shared vocabulary's i18n key so
 * every surface says the same word for the same state.
 */

import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import { BAND_COLOR_TOKENS, bandLabelKey, resolveBand } from '@/shared/types/health';
import type { HealthBand } from '@/shared/types/health';

/** Band → Badge variant. `unknown` is neutral, not a warning shade. */
const BAND_VARIANT: Record<HealthBand, 'success' | 'warning' | 'danger' | 'default'> = {
  healthy: 'success',
  unknown: 'default',
  degraded: 'warning',
  error: 'danger',
};

export interface BandBadgeProps {
  band: HealthBand | string;
  /** Show a colour dot as well as the variant fill, for use on busy rows. */
  showDot?: boolean;
  className?: string;
}

export function BandBadge({ band, showDot = false, className }: BandBadgeProps) {
  const { t } = useI18n('settings');
  const resolved = resolveBand(band);

  return (
    <Badge variant={BAND_VARIANT[resolved]} className={className}>
      {showDot && (
        <span
          aria-hidden="true"
          className="mr-1.5 inline-block h-1.5 w-1.5 rounded-full align-middle"
          style={{ backgroundColor: BAND_COLOR_TOKENS[resolved] }}
        />
      )}
      {t(`common:HEALTH.BAND.${bandLabelKey(resolved)}`)}
    </Badge>
  );
}

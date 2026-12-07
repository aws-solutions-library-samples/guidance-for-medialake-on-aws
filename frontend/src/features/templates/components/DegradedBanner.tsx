/**
 * The degraded-mode banner.
 *
 * The page must say plainly what an outage cost. Two things must be
 * named, not implied: the **withdrawn features** and the **ordering change** —
 * a listing quietly sorted differently is worse than one that says so, because
 * the user reads it as the usual order and draws the wrong conclusion about
 * what is newest.
 *
 * When a partition leg could not be served the omitted scope is declared too,
 * rather than returning a quietly narrower set.
 */
import { AlertTriangle } from 'lucide-react';

import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';

import { tierGlyphColor, tierStyle } from '../config/statusTiers';
import type { CatalogListSummary } from '../types';

interface DegradedBannerProps {
  summary: CatalogListSummary;
}

export function DegradedBanner({ summary }: DegradedBannerProps) {
  const { t } = useI18n();

  if (!summary.degraded) return null;

  const withdrawn = (summary.withdrawn ?? []).map((feature) =>
    t(`templates:DEGRADED.FEATURES.${toKeySegment(feature)}`, { defaultValue: feature })
  );
  const omitted = summary.omittedPartitions ?? [];

  return (
    <div
      // Banner weight: lower fill, stronger border. Not glass — this sits inside
      // a glass card already, and glass on glass stops being legible.
      role="status"
      className="mb-3 flex items-start gap-2 rounded-lg border px-3 py-2 text-sm"
      style={tierStyle('warning', 'banner')}
    >
      <AlertTriangle
        aria-hidden="true"
        className="mt-0.5 size-4 shrink-0"
        style={{ color: tierGlyphColor('warning') }}
      />
      <div className="space-y-1">
        <p className="font-medium">{t('templates:DEGRADED.TITLE')}</p>
        {withdrawn.length > 0 && (
          <p>{t('templates:DEGRADED.WITHDRAWN', { features: withdrawn.join(', ') })}</p>
        )}
        <p>{t('templates:DEGRADED.ORDERING')}</p>
        {omitted.length > 0 && (
          <p>{t('templates:DEGRADED.OMITTED_SCOPE', { scopes: omitted.join(', ') })}</p>
        )}
      </div>
    </div>
  );
}

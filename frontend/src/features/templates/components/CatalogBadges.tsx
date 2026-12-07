/**
 * Catalog row badges and the em-dash empty cell.
 *
 * Two rules carry the weight here:
 *
 * 1. **Every badge renders a server-decided state**. Nothing on this
 *    surface asks "is this entry eligible" — it asks "what did the server say".
 * 2. **A badge never relies on colour alone.** Each carries a literal label and a
 *    glyph, and the three badges differ on hue, glyph and row treatment, so two
 *    on one row still resolve.
 *
 * Labels take the derived AA-safe tier ink; glyphs and borders take the raw hue,
 * being redundant with the label.
 */
import { AlertTriangle, ArrowUpRight, Globe } from 'lucide-react';

import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';

import { CATALOG_BADGE_TIERS, catalogBadgesFor, type CatalogBadge } from '../config/catalogBadges';
import { tierGlyphColor, tierStyle } from '../config/statusTiers';
import type { CatalogEntry } from '../types';

const BADGE_GLYPHS: Record<CatalogBadge, typeof Globe> = {
  imported: ArrowUpRight,
  deprecated: AlertTriangle,
  region_restricted: Globe,
};

/**
 * A cell with nothing to show.
 *
 * Never blank, and never an unlabelled em-dash: the dash is decoration (it fails
 * contrast as informational text), so the meaning is carried by an sr-only word
 * and the dash is hidden from the accessibility tree. A screen reader hears
 * "none", not "em dash" and not silence.
 */
export function EmptyCell() {
  const { t } = useI18n('templates');
  return (
    <>
      <span aria-hidden="true" className="text-text-secondary">
        —
      </span>
      <span className="sr-only">{t('templates:CATALOG.NONE')}</span>
    </>
  );
}

interface CatalogBadgesProps {
  entry: CatalogEntry;
}

/** The badges one entry carries, or an empty cell when it carries none. */
export function CatalogBadges({ entry }: CatalogBadgesProps) {
  const { t } = useI18n('templates');
  const badges = catalogBadgesFor(entry);

  if (badges.length === 0) return <EmptyCell />;

  return (
    <span className="flex flex-wrap items-center gap-1">
      {badges.map((badge) => {
        const tier = CATALOG_BADGE_TIERS[badge];
        const Glyph = BADGE_GLYPHS[badge];
        return (
          <span
            key={badge}
            // Full radius: this describes a state. Full opacity always — the
            // deprecated row dims its *decoration*, never this badge or any text.
            className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium"
            style={tierStyle(tier)}
          >
            <Glyph aria-hidden="true" className="size-3" style={{ color: tierGlyphColor(tier) }} />
            {t(`templates:CATALOG.BADGE.${toKeySegment(badge)}`)}
          </span>
        );
      })}
    </span>
  );
}

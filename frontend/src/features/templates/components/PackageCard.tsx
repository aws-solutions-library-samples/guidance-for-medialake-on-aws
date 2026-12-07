/**
 * `PackageCard` — one package, as a card in the featured rail.
 *
 * ## One target, not two
 *
 * The whole card is a single `Link` to the entry detail. There is no "Use package"
 * button on the card and no linked category chip, for two reasons that point the
 * same way: a link nested inside a link is invalid HTML and unreachable by
 * keyboard, and importing a package has real downstream effects, so the action
 * belongs on the detail page behind its eligibility and binding checks rather than
 * one click from a rail that rotates. Chips here are presentational.
 *
 * ## Badges are the table's badges
 *
 * `CatalogBadges` is reused rather than restyled, so "Imported" on a card and
 * "Imported" in the Status column are the same fact with the same appearance —
 * and, more importantly, the same three-valued reading of `imported`:
 * `catalogBadgesFor` fires on `=== true` only, so an unanswered `imported`
 * (degraded listing, which issues no imports read at all) renders no badge rather
 * than an "available" claim the server never made.
 *
 * ## No decorative header band
 *
 * There WAS a gradient band across the top holding the category chip and the
 * version. It went, because it spent ~80px of every card on two short strings that
 * fit perfectly well beside the title and in the chip row — an empty-looking bar
 * that made the card tall without telling anyone anything. Nothing was dropped
 * with it: the category is the leading chip and the version sits next to the name.
 *
 * Colours are semantic tokens only.
 */
import { Link } from '@tanstack/react-router';
import { ArrowRight } from 'lucide-react';

import { useI18n } from '@/i18n';
import { Chip, Surface } from '@/shared/components/ui/primitives';

import { catalogBadgesFor } from '../config/catalogBadges';
import { entryId, entryVersion, resourceTotal, type CatalogEntry } from '../types';
import { CatalogBadges } from './CatalogBadges';

/** Tags shown before the overflow count. Two fits one line at the tighter width. */
const VISIBLE_TAGS = 2;

export interface PackageCardProps {
  entry: CatalogEntry;
}

export function PackageCard({ entry }: PackageCardProps) {
  const { t } = useI18n('templates');
  const badges = catalogBadgesFor(entry);
  const total = resourceTotal(entry);
  const version = entryVersion(entry);
  const visibleTags = entry.tags.slice(0, VISIBLE_TAGS);
  const overflowTags = entry.tags.length - visibleTags.length;

  return (
    <Link
      to={'/workflows/templates/$entryId' as string}
      params={{ entryId: entryId(entry) } as Record<string, string>}
      // The rail only ever holds packages, so the plane is known here and the
      // detail page is spared probing one endpoint and falling back to the other.
      search={{ plane: 'package' } as Record<string, string>}
      className="group block h-full rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--color-background)]"
    >
      {/* `raised` deliberately: it is the one variant with no backdrop blur, so a
          card can sit inside a glass panel without the muddy glass-on-glass stack.
          `hover` gives it the shared lift, which is a transform — GPU-friendly, and
          neutralised under prefers-reduced-motion by the global rule. */}
      <Surface
        variant="raised"
        hover
        className="flex h-full flex-col gap-1.5 p-3"
        data-testid={`package-card-${entryId(entry)}`}
      >
        <div className="flex items-start justify-between gap-2">
          <h3 className="text-text line-clamp-2 text-sm font-semibold leading-snug">
            {entry.name}
          </h3>
          {version ? (
            <span className="text-text-secondary shrink-0 font-mono text-[10px] tabular-nums">
              {version}
            </span>
          ) : null}
        </div>

        {entry.description ? (
          <p className="text-text-secondary line-clamp-2 text-xs leading-snug">
            {entry.description}
          </p>
        ) : null}

        {entry.category || visibleTags.length > 0 ? (
          <span className="flex flex-wrap items-center gap-1">
            {/* Category leads and takes `soft`, so it reads as the package's one
                classification rather than as another free-form tag. */}
            {entry.category ? (
              <Chip size="sm" variant="soft">
                {entry.category}
              </Chip>
            ) : null}
            {visibleTags.map((tag) => (
              <Chip key={tag} size="sm" variant="default">
                {tag}
              </Chip>
            ))}
            {overflowTags > 0 ? (
              <span className="text-text-secondary text-[10px] tabular-nums">
                {t('templates:CATALOG.RAIL.TAG_OVERFLOW', { count: overflowTags })}
              </span>
            ) : null}
          </span>
        ) : null}

        {/* Badges carry server-decided state, so they sit with the metadata.
            Rendered only when there are any — `CatalogBadges` falls back to an
            em-dash empty cell, which is right in a table column and wrong
            floating inside a card. */}
        {badges.length > 0 ? <CatalogBadges entry={entry} /> : null}

        <div className="mt-auto flex items-center justify-between gap-2 pt-1">
          {total !== null ? (
            <span className="text-text-secondary text-[10px] tabular-nums">
              {t('templates:CATALOG.RAIL.RESOURCE_COUNT', { count: total })}
            </span>
          ) : (
            <span />
          )}
          <span className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--color-primary)]">
            {t('templates:CATALOG.RAIL.VIEW')}
            <ArrowRight aria-hidden="true" className="size-3" />
          </span>
        </div>
      </Surface>
    </Link>
  );
}

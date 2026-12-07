/**
 * Version currency, rendered — the ONE component every currency surface uses.
 *
 * Two exports, one file, because the two surfaces must not drift:
 *
 * - `UpdateAvailableChip` — the nudge. Renders **only** when the server said
 *   `update_available`; warning tier with a literal label and a glyph
 *   (`CircleArrowUp`, deliberately distinct from the deprecated badge's
 *   `AlertTriangle`, which shares the tier — two warnings on one screen must
 *   resolve by glyph, not colour). The detail variant carries the click-through,
 *   and it goes to the **update** when the server told us which job created the
 *   resource. That is the only destination that acts on the nudge: a fresh import
 *   makes a second independent resource and leaves this one stale forever (AR31).
 *   Without a `sourceJobId` it falls back to the source entry, which is honest —
 *   there is nothing to update from.
 *
 * - `TemplateVersionCell` — the list column. Mono versions; a row with no
 *   template lineage renders the em-dash whose accessible text reads "none".
 *
 * Both render from a `UpdateAvailabilityItem` produced by `useTemplateUpdateAvailability` — the
 * single bulk endpoint — never from a second call or a denormalised flag.
 */
import { Link } from '@tanstack/react-router';
import { CircleArrowUp } from 'lucide-react';

import { useI18n } from '@/i18n';

import { tierGlyphColor, tierStyle } from '../config/statusTiers';
import type { UpdateAvailabilityItem } from '../api/updateAvailability';
import { EmptyCell } from './CatalogBadges';

/**
 * Where the chip's click-through goes.
 *
 * The **update** when we know which job created the resource: that is the one
 * destination that acts on the nudge rather than merely explaining it. A fresh
 * import from the catalog produces a second independent resource and leaves this
 * one flagged out of date permanently (AR31), so routing there by default would
 * point every user at the wrong remedy.
 *
 * Otherwise the source entry's catalog detail. Internal templates have no detail
 * page in this release, so their chip links to the catalog index, where they are
 * listed — an honest destination rather than a dead route.
 */
function entryLink(item: UpdateAvailabilityItem): {
  to: string;
  params?: Record<string, string>;
  search?: Record<string, string>;
} {
  if (item.sourceJobId) {
    return {
      to: '/workflows/templates/imports/$jobId',
      params: { jobId: item.sourceJobId },
    };
  }
  const entry = item.entry;
  if (!entry || entry.plane === 'internal_template') {
    return { to: '/workflows/templates' };
  }
  return {
    to: '/workflows/templates/$entryId',
    params: { entryId: entry.entryId },
    search: { plane: entry.plane },
  };
}

export interface UpdateAvailableChipProps {
  /** The row's currency answer; the chip renders only for `update_available`. */
  item: UpdateAvailabilityItem | undefined;
  /**
   * `row` — the pipelines-list nudge beside the name.
   * `detail` — the pipeline detail surface; carries the catalog click-through.
   */
  surface: 'row' | 'detail';
}

export function UpdateAvailableChip({ item, surface }: UpdateAvailableChipProps) {
  const { t } = useI18n('templates');

  // Only in that case (no chip for current, no chip for unknown, no
  // calm-grey placeholder. Absence is the signal's other half.
  if (item?.status !== 'update_available' || !item.newestVisibleVersion) return null;

  const label = t('templates:CURRENCY.UPDATE_AVAILABLE', {
    version: item.newestVisibleVersion,
  });

  const chip = (
    <span
      className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium"
      style={tierStyle('warning')}
      data-currency-chip={surface}
    >
      <CircleArrowUp
        aria-hidden="true"
        className="size-3"
        style={{ color: tierGlyphColor('warning') }}
      />
      {label}
    </span>
  );

  if (surface === 'detail' && (item.sourceJobId || item.entry)) {
    const link = entryLink(item);
    return (
      <Link
        to={link.to}
        params={link.params}
        search={link.search}
        aria-label={
          item.sourceJobId
            ? t('templates:CURRENCY.UPDATE_TO_VERSION', { version: item.newestVisibleVersion })
            : t('templates:CURRENCY.VIEW_SOURCE', { version: item.newestVisibleVersion })
        }
        className="hover:opacity-80 transition-opacity"
      >
        {chip}
      </Link>
    );
  }
  return chip;
}

export interface TemplateVersionCellProps {
  item: UpdateAvailabilityItem | undefined;
}

/**
 * The template-version column body (7.2): the version the pipeline came from,
 * with the available version alongside when a newer one exists. Versions are
 * mono. No lineage — and any answer that carries no version — is the labelled
 * em-dash, not an error and not an empty badge.
 */
export function TemplateVersionCell({ item }: TemplateVersionCellProps) {
  const { t } = useI18n('templates');

  if (!item?.importedVersion) return <EmptyCell />;

  return (
    <span className="inline-flex flex-col items-center gap-0.5 text-center leading-tight">
      <span className="whitespace-nowrap font-mono text-xs text-text">{item.importedVersion}</span>
      {item.status === 'update_available' && item.newestVisibleVersion && (
        <span className="whitespace-nowrap font-mono text-[11px] text-text-secondary">
          {t('templates:CURRENCY.AVAILABLE_SUFFIX', { version: item.newestVisibleVersion })}
        </span>
      )}
    </span>
  );
}

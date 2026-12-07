/**
 * Update availability, rendered — the ONE chip every version surface uses.
 *
 * Renders from a shared {@link UpdateAvailability} answer, produced by whichever
 * domain owns the resource (templates, nodes, schemas, prompts, connectors).
 * The two surfaces must not drift, so there is one component and one glyph/tier
 * mapping:
 *
 * - update available → `warning` tier + `CircleArrowUp` (the nudge).
 * - deprecated → `warning` tier + `AlertTriangle` (two warnings on one screen
 *   must resolve by glyph, not colour — matches the pre-existing convention).
 *
 * It renders **only** when the answer nudges (`update_available`, or a
 * `deprecated` flag with a suggested target). Absence is the signal's other
 * half — no chip for `current`, none for `no_lineage`. The click-through/action
 * is decided by `remedy.kind`, but this component is presentation-only: callers
 * pass an `onAct`/link via the `remedy`-aware wrappers per surface. Here we
 * render the chip and, when a caller supplies `renderLink`, wrap it.
 *
 * Colour never appears as a literal — it resolves through the `--tier-*`
 * semantic tokens, the same tokens the templates feature's `tierStyle` uses, so
 * a shared chip and a feature pill cannot wash differently.
 */
import type { ReactNode } from 'react';
import { AlertTriangle, CircleArrowUp } from 'lucide-react';

import { useI18n } from '@/i18n';

import type { UpdateAvailability } from '@/shared/api/updateAvailability';

type Tier = 'warning';

/** Pill recipe shared with `tierStyle('warning','pill')` — tokens, never hues. */
function tierStyle(tier: Tier): { color: string; backgroundColor: string; borderColor: string } {
  return {
    color: `var(--tier-${tier}-ink)`,
    backgroundColor: `color-mix(in srgb, var(--tier-${tier}-raw) calc(var(--tier-fill-alpha) * 100%), transparent)`,
    borderColor: `color-mix(in srgb, var(--tier-${tier}-raw) calc(var(--tier-border-alpha) * 100%), transparent)`,
  };
}

function tierGlyphColor(tier: Tier): string {
  return `var(--tier-${tier}-raw)`;
}

export interface UpdateAvailabilityChipProps {
  /** The resource's answer; the chip renders only when it nudges. */
  item: UpdateAvailability | undefined;
  /**
   * `row` — beside a name in a list.
   * `detail` — a detail surface; typically carries the click-through.
   */
  surface: 'row' | 'detail';
  /**
   * Optional wrapper for the click-through, provided per surface (a router
   * `<Link>`, a button). Kept out of the shared component so it stays free of
   * any one router or action mechanism — `remedy.kind` tells the caller what to
   * wire. Only consulted on the `detail` surface.
   */
  renderLink?: (chip: ReactNode, item: UpdateAvailability) => ReactNode;
}

/** True iff the answer warrants a chip at all. */
function nudges(item: UpdateAvailability | undefined): item is UpdateAvailability {
  if (!item) return false;
  if (item.state === 'update_available' && item.latestVersion) return true;
  // A deprecated source with somewhere to go is still worth surfacing even at
  // the latest visible version (the node case).
  if (item.deprecated && item.remedy?.suggestedVersion) return true;
  return false;
}

export function UpdateAvailabilityChip({ item, surface, renderLink }: UpdateAvailabilityChipProps) {
  const { t } = useI18n('common');

  if (!nudges(item)) return null;

  const isDeprecated = !!item.deprecated && item.state !== 'update_available';
  const version = item.latestVersion ?? item.remedy?.suggestedVersion ?? '';
  const Glyph = isDeprecated ? AlertTriangle : CircleArrowUp;
  const label = isDeprecated
    ? t('common:UPDATE_AVAILABILITY.DEPRECATED')
    : t('common:UPDATE_AVAILABILITY.UPDATE_AVAILABLE', { version });

  const chip = (
    <span
      className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium"
      style={tierStyle('warning')}
      data-update-availability-chip={surface}
    >
      <Glyph aria-hidden="true" className="size-3" style={{ color: tierGlyphColor('warning') }} />
      {label}
      {item.hasBreakingChanges && !isDeprecated && (
        <span className="opacity-80">· {t('common:UPDATE_AVAILABILITY.BREAKING')}</span>
      )}
    </span>
  );

  if (surface === 'detail' && renderLink) {
    return <>{renderLink(chip, item)}</>;
  }
  return chip;
}

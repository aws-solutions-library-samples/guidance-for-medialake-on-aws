/**
 * "N node updates available" — the aggregate node-version nudge on a pipeline.
 *
 * Distinct from the per-node badge on the canvas and from the template chip:
 * this is the list/header roll-up that tells a user a pipeline has system nodes
 * with newer versions, without enumerating them. Renders nothing at zero —
 * absence is the signal's other half, the same rule the shared chip follows.
 *
 * Uses the same warning tier + `CircleArrowUp` glyph as the shared
 * `UpdateAvailabilityChip` so the two nudges read as one family.
 */
import { CircleArrowUp } from 'lucide-react';

import { useI18n } from '@/i18n';

export interface NodeUpdatesChipProps {
  /** How many of the pipeline's nodes have an update or are deprecated. */
  count: number;
}

export function NodeUpdatesChip({ count }: NodeUpdatesChipProps) {
  const { t } = useI18n('common');
  if (count <= 0) return null;

  return (
    <span
      className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium"
      style={{
        color: 'var(--tier-warning-ink)',
        backgroundColor:
          'color-mix(in srgb, var(--tier-warning-raw) calc(var(--tier-fill-alpha) * 100%), transparent)',
        borderColor:
          'color-mix(in srgb, var(--tier-warning-raw) calc(var(--tier-border-alpha) * 100%), transparent)',
      }}
      data-node-updates-chip
    >
      <CircleArrowUp
        aria-hidden="true"
        className="size-3"
        style={{ color: 'var(--tier-warning-raw)' }}
      />
      {t('common:UPDATE_AVAILABILITY.NODE_UPDATES_AVAILABLE', { count })}
    </span>
  );
}

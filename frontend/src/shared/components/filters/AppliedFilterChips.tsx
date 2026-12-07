/**
 * AppliedFilterChips — one dismissible chip per active filter, plus one clear-all.
 *
 * This is the answer to "what is filtered", which is a different question from
 * "what could be filtered" and needs its own surface. The facet controls answer the
 * second; once a panel is scrolled past or a value is set and forgotten, only chips
 * answer the first. A user looking at 47 of 3,812 runs needs one place to read why.
 *
 * Generalised out of the templates catalog so it is not tied to one feature's axis
 * union: a chip is just `{ id, label, onRemove }`, and the caller decides what an
 * axis is and how a value is worded.
 *
 * Clear-all is deliberately FULL SCOPE — it removes every chip the caller passed.
 * The executions page previously had a "Clear" that reset five of its seven filters
 * and lived inside the collapsible panel, so the two filters it did not reset were
 * both invisible and unreachable from it.
 */

import { useI18n } from '@/i18n';
import { Button, Chip } from '@/shared/components/ui/primitives';

export interface AppliedFilterChip {
  /** Stable identity for the chip (axis + value is a good choice). */
  id: string;
  /**
   * Fully-worded, already-translated label — "Status: failed", not "failed".
   * The axis has to be in the chip: a bare value is ambiguous once several axes
   * are active, and it is the axis that tells you which control to go fix.
   */
  label: string;
  onRemove: () => void;
}

export interface AppliedFilterChipsProps {
  chips: AppliedFilterChip[];
  onClearAll: () => void;
  /** Optional trailing content (e.g. a result count line or a scope toggle). */
  children?: React.ReactNode;
  className?: string;
}

export function AppliedFilterChips({
  chips,
  onClearAll,
  children,
  className,
}: AppliedFilterChipsProps) {
  const { t } = useI18n('common');

  // Nothing applied and nothing trailing → render nothing rather than an empty
  // bar, so the row never occupies space it has no content for.
  if (chips.length === 0 && !children) return null;

  return (
    <div className={className}>
      <div
        className="flex flex-wrap items-center gap-2"
        // A GROUP, not a list: these are controls, and the accessible name tells a
        // screen-reader user why the result set is narrowed before they reach the
        // individual chips. Only when there is something applied — an unnamed
        // wrapper around nothing but a count line is not a filter group.
        role={chips.length > 0 ? 'group' : undefined}
        aria-label={chips.length > 0 ? t('FILTERS.APPLIED') : undefined}
      >
        {chips.length > 0 && (
          <>
            <span className="text-text-secondary text-xs">{t('FILTERS.APPLIED')}</span>
            {chips.map((chip) => (
              <Chip
                key={chip.id}
                size="sm"
                color="default"
                // Names the CLOSE BUTTON, not the chip wrapper. Several chips are on
                // screen together, and the primitive's default leaves every one of
                // their buttons called "Remove" — a list of indistinguishable
                // controls with no way to tell which filter each drops.
                closeLabel={t('FILTERS.REMOVE_FILTER', { filter: chip.label })}
                onClose={chip.onRemove}
              >
                {chip.label}
              </Chip>
            ))}
            <Button size="sm" variant="ghost" onPress={onClearAll}>
              {t('FILTERS.CLEAR_ALL')}
            </Button>
          </>
        )}
        {children}
      </div>
    </div>
  );
}

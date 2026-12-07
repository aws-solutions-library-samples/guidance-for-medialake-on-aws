/**
 * PanelSectionToolbar — the one toolbar every side-panel section uses.
 *
 * Before this existed, each tab in the asset-detail rails hand-rolled its own
 * toolbar and they had all drifted apart: three of eight tabs had a filter input
 * (two raw `<input>`, one `Input` primitive), two had "collapse all" controls
 * built from a chevron GLYPH baked into the translation string (`"⌃ all"`), and
 * there were four incompatible chip implementations — `Button`-as-chip,
 * `ToggleButton`-as-chip, `Button`-as-scroll-jump-link, and none at all. Same
 * visual affordance, different behaviour, different sizes.
 *
 * This owns all three controls so a section cannot drift again:
 *
 * ```text
 * ┌──┬──┬──────────────────────────────┐   row 1: collapse / expand / filter
 * │ ⌃│ ⌄│ Filter …                     │
 * ├──┴──┴──────────────────────────────┤
 * │ (All) (One) (Two)                  │   row 2: chips, All always first
 * └────────────────────────────────────┘
 * ```
 *
 * The filter is REQUIRED — that is the point; every section filters the same
 * way. Chevrons and chips are opt-in, because not every section has collapsible
 * cards or a second filter dimension.
 */

import { memo, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input } from '@/shared/components/ui/primitives';

/**
 * Height, in px, of every control on the toolbar's first row.
 *
 * `Input size="sm"` resolves to `px-2.5 py-1.5 text-sm` = 20px line box + 12px
 * padding + 2px border = 34px, and the chevron buttons match it so the row reads
 * as one strip. Kept as a constant because the relationship is invisible: the
 * input derives its height from padding, the buttons are told theirs.
 */
const CONTROL_HEIGHT = 34;

/**
 * Width, in px, of a chevron button.
 *
 * Narrower than it is tall: the chevrons are bare glyphs with no box, so their
 * width only needs to be a comfortable hit target, and every pixel saved here
 * goes to the filter input — which shares a ~320px rail with them. 24px is the
 * WCAG 2.5.8 minimum target size, so this is as narrow as it can honestly go.
 */
const CONTROL_WIDTH = 24;

/** Icon size, in px, for the collapse / expand chevrons. */
const CHEVRON_ICON_SIZE = 18;

/**
 * Id of the always-present "show everything" chip.
 *
 * Callers compare their filter state against this rather than spelling `'all'`,
 * so the unfiltered case cannot be named three different things in three tabs.
 */
export const ALL_CHIP_ID = 'all';

/** One selectable filter chip. */
export interface PanelToolbarChip {
  /** Stable id, compared against `activeChip`. Must not be {@link ALL_CHIP_ID}. */
  id: string;
  /** Visible label. Data-derived labels are fine; they are not translated. */
  label: string;
}

export interface PanelSectionToolbarProps {
  /** Current filter text. */
  query: string;
  /** Called with the new filter text. */
  onQueryChange: (query: string) => void;
  /** Placeholder AND accessible name for the filter input. */
  filterPlaceholder: string;

  /**
   * Collapse every card in the section. Pass BOTH this and `onExpandAll` to get
   * the chevrons, or neither to omit them — a section with nothing collapsible
   * should not show dead controls.
   */
  onCollapseAll?: () => void;
  /** Expand every card in the section. See {@link onCollapseAll}. */
  onExpandAll?: () => void;

  /**
   * Chips to show after the "All" chip. Do not include an All entry yourself —
   * in `filter` mode the toolbar prepends it, which is what guarantees it is
   * present and first everywhere. Omit to hide the chip row.
   */
  chips?: PanelToolbarChip[];
  /**
   * What the chips MEAN, which decides whether an "All" chip exists:
   *
   * - `filter` (default) — chips narrow what is already on screen, so "All" is a
   *   meaningful peer value and is prepended.
   * - `select` — chips pick exactly one of several mutually exclusive data
   *   sources, so there is no coherent "all of them at once" and no All chip.
   *   Used by the embedded-metadata rail, where each chip is a different file
   *   and two files can carry the same standard: merging them would render two
   *   contradictory cards for one standard.
   *
   * Named rather than a `hideAllChip` boolean so the exception has to state its
   * reason at the call site.
   */
  chipMode?: 'filter' | 'select';
  /** Currently selected chip id. In `filter` mode {@link ALL_CHIP_ID} means unfiltered. */
  activeChip?: string;
  /** Called with the newly selected chip id. */
  onChipChange?: (id: string) => void;
  /** Accessible name for the chip group, e.g. "Filter by namespace". */
  chipGroupLabel?: string;
  /** Overrides the "All" chip's label where a section wants wording of its own. */
  allChipLabel?: string;

  /** Extra content on the chip row, right-aligned (counts, clear-filters, …). */
  children?: ReactNode;
  className?: string;
}

/**
 * Chip styling, shared by the All chip and the rest.
 *
 * Taken from the comments/reviews tab, which is the look being standardised on:
 * a pill with a constant border, filled with primary when active and transparent
 * when not — so only the fill changes and the row does not reflow on selection.
 * `Button` (not `ToggleButton`) because `Button` merges caller classes through
 * tailwind-merge, so these overrides reliably beat the primitive's own
 * `rounded-xl` and size padding; `ToggleButton` composes with plain clsx and the
 * result would depend on stylesheet order.
 */
const CHIP_CLASSES = 'h-6 min-w-0 rounded-full border border-border px-2.5 text-[10px]';

/**
 * Chevron styling: a glyph, not a button.
 *
 * `hover:bg-transparent` and `border-transparent` override the ghost variant's
 * own hover fill and border — they land because `Button` composes caller classes
 * through tailwind-merge, so the later utility genuinely wins. `rounded-md` is
 * kept only to shape the focus ring, which must stay visible for keyboard users.
 */
const CHEVRON_CLASSES = [
  'shrink-0 p-0 rounded-md',
  'border-transparent bg-transparent hover:bg-transparent',
  'text-text-secondary hover:text-primary',
].join(' ');

export const PanelSectionToolbar = memo(function PanelSectionToolbar({
  query,
  onQueryChange,
  filterPlaceholder,
  onCollapseAll,
  onExpandAll,
  chips,
  chipMode = 'filter',
  activeChip = ALL_CHIP_ID,
  onChipChange,
  chipGroupLabel,
  allChipLabel,
  children,
  className,
}: PanelSectionToolbarProps) {
  const { t } = useI18n(['common']);

  // Both or neither: one chevron alone is a broken affordance.
  const showCollapseControls = onCollapseAll != null && onExpandAll != null;
  const showChips = chips != null && onChipChange != null;

  const allChips: PanelToolbarChip[] = !showChips
    ? []
    : chipMode === 'filter'
      ? [{ id: ALL_CHIP_ID, label: allChipLabel ?? t('common:LABELS.ALL') }, ...chips]
      : chips;

  return (
    <div className={clsx('flex flex-col gap-1.5', className)}>
      <div className="flex items-center gap-1">
        {showCollapseControls && (
          <>
            <Button
              variant="ghost"
              onPress={onCollapseAll}
              aria-label={t('common:ACTIONS.COLLAPSE_ALL')}
              // Bare glyph: no border, no fill, not even on hover — it reads as a
              // chevron rather than a button, and hands its width to the input.
              // Feedback is colour, matching the panel tab bar's icons.
              className={CHEVRON_CLASSES}
              style={{ width: CONTROL_WIDTH, height: CONTROL_HEIGHT }}
            >
              <ChevronUp size={CHEVRON_ICON_SIZE} aria-hidden="true" />
            </Button>
            <Button
              variant="ghost"
              onPress={onExpandAll}
              aria-label={t('common:ACTIONS.EXPAND_ALL')}
              className={CHEVRON_CLASSES}
              style={{ width: CONTROL_WIDTH, height: CONTROL_HEIGHT }}
            >
              <ChevronDown size={CHEVRON_ICON_SIZE} aria-hidden="true" />
            </Button>
          </>
        )}
        <Input
          value={query}
          onChange={onQueryChange}
          size="sm"
          placeholder={filterPlaceholder}
          aria-label={filterPlaceholder}
          className="min-w-0 flex-1"
        />
      </div>

      {(showChips || children != null) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {showChips && (
            <div
              className="flex flex-wrap items-center gap-1.5"
              role="group"
              aria-label={chipGroupLabel}
            >
              {allChips.map((chip) => {
                const isActive = chip.id === activeChip;
                return (
                  <Button
                    key={chip.id}
                    variant={isActive ? 'primary' : 'ghost'}
                    size="sm"
                    // Single-select, and always exactly one active: re-pressing
                    // the active chip is a no-op rather than clearing to an
                    // unfiltered-but-unmarked state. `All` is a peer value that
                    // widens the predicate, not a "clear the others" button.
                    onPress={() => onChipChange(chip.id)}
                    // The primitive carries no pressed state of its own, so the
                    // selection would otherwise be visual-only for screen readers.
                    aria-pressed={isActive}
                    className={CHIP_CLASSES}
                    data-testid={`panel-chip-${chip.id}`}
                  >
                    {chip.label}
                  </Button>
                );
              })}
            </div>
          )}
          {children != null && <div className="ml-auto flex items-center gap-1.5">{children}</div>}
        </div>
      )}
    </div>
  );
});

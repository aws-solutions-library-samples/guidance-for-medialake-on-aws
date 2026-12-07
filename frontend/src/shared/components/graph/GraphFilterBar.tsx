/**
 * Chips for narrowing the neighbourhood on screen.
 *
 * The vocabulary is LEARNED from the graph (see `graphFilterVocabulary`), so a chip can
 * never offer a type or kind that would empty the canvas, and the counts let a reader
 * predict what a press will do before pressing it.
 *
 * Two axes, because they answer different questions — "which relationships" and "which
 * sorts of thing" — and a reader looking for a production's vendors wants the first while
 * a reader drowning in asset nodes wants the second. Both are multi-select and both
 * default to everything.
 *
 * ## The chips are `ToggleButton`s, not styled `Button`s
 *
 * A multi-select filter chip IS a toggle, and the design system has the primitive for it:
 * RAC's `ToggleButton` carries `aria-pressed` itself and takes its selected treatment from
 * the theme. The first cut hand-rolled that — `variant={selected ? 'primary' : 'ghost'}`
 * plus a manual `aria-pressed` — which reimplements a primitive badly: the pressed look
 * was one component's opinion rather than the system's, so it could drift from every other
 * toggle in the app when a theme changed.
 *
 * "All" stays a plain `Button`, because it is NOT a toggle: it is the CLEARED state, so it
 * reads active exactly when nothing is selected and pressing it clears rather than adds.
 * `aria-current` is the honest annotation for that, and it is what stops "All + Locations"
 * from becoming a contradictory selection.
 *
 * Renders nothing when there is at most one option on both axes — a filter that cannot
 * change the picture is the dead affordance this component set refuses elsewhere.
 */

import { Button, ToggleButton } from '@/shared/components/ui/primitives';

import type { GraphFilterSelection } from './graphFilter';
import type { GraphFilterLabels } from './labels';

export interface GraphFilterBarProps {
  types: { value: string; count: number }[];
  kinds: { value: string; count: number }[];
  selection: GraphFilterSelection;
  onSelection: (selection: GraphFilterSelection) => void;
  labels: GraphFilterLabels;
  /** Renders a kind as words. Injected: "asset" is domain vocabulary, not graph vocabulary. */
  kindLabel?: (kind: string) => string;
}

/**
 * Pill geometry, shared by the toggles and by "All" so the row reads as one set.
 *
 * Padding goes through `style` rather than a class: both primitives compose with `clsx`
 * rather than `tailwind-merge`, so a caller's `px-*` does not REPLACE the size variant's —
 * both land in the class list and stylesheet order decides, which is how a 28px button
 * ended up with 12px of padding and a 2px glyph elsewhere in this feature.
 */
const CHIP = 'h-6 min-w-0 rounded-full text-micro-1';
const CHIP_STYLE = { paddingInline: 10, paddingBlock: 0 } as const;

/**
 * The count beside a chip's name.
 *
 * `opacity` rather than a muted colour TOKEN, deliberately: the chip's foreground flips
 * between the default text colour and the on-primary colour when it is selected, and a
 * fixed muted token would be legible against one and not the other. An alpha rides
 * whatever the primitive chose.
 */
function ChipCount({ count, mono = false }: { count: number; mono?: boolean }) {
  return <span className={`ml-1 opacity-70${mono ? ' font-mono' : ''}`}>{count}</span>;
}

export function GraphFilterBar({
  types,
  kinds,
  selection,
  onSelection,
  labels,
  kindLabel = (kind) => kind,
}: GraphFilterBarProps) {
  // One option on an axis means that axis explains nothing; one option on both means the
  // whole bar explains nothing.
  const showTypes = types.length > 1;
  const showKinds = kinds.length > 1;
  if (!showTypes && !showKinds) return null;

  const toggle = (axis: 'types' | 'kinds', value: string) => {
    const current = selection[axis];
    onSelection({
      ...selection,
      [axis]: current.includes(value)
        ? current.filter((entry) => entry !== value)
        : [...current, value],
    });
  };

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5" data-testid="graph-filter-bar">
      {showKinds ? (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-micro-1 uppercase tracking-[0.08em] text-ev-micro-muted">
            {labels.kinds}
          </span>
          <Button
            variant={selection.kinds.length === 0 ? 'primary' : 'ghost'}
            size="sm"
            onPress={() => onSelection({ ...selection, kinds: [] })}
            aria-current={selection.kinds.length === 0 ? 'true' : undefined}
            data-testid="graph-filter-kind-all"
            className={CHIP}
            style={CHIP_STYLE}
          >
            {labels.all}
          </Button>
          {kinds.map(({ value, count }) => (
            <ToggleButton
              key={value}
              size="sm"
              isSelected={selection.kinds.includes(value)}
              onChange={() => toggle('kinds', value)}
              data-testid={`graph-filter-kind-${value}`}
              className={CHIP}
              style={CHIP_STYLE}
            >
              {kindLabel(value)}
              <ChipCount count={count} mono />
            </ToggleButton>
          ))}
        </div>
      ) : null}

      {showTypes ? (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-micro-1 uppercase tracking-[0.08em] text-ev-micro-muted">
            {labels.relationships}
          </span>
          <Button
            variant={selection.types.length === 0 ? 'primary' : 'ghost'}
            size="sm"
            onPress={() => onSelection({ ...selection, types: [] })}
            aria-current={selection.types.length === 0 ? 'true' : undefined}
            data-testid="graph-filter-type-all"
            className={CHIP}
            style={CHIP_STYLE}
          >
            {labels.all}
          </Button>
          {types.map(({ value, count }) => (
            <ToggleButton
              key={value}
              size="sm"
              isSelected={selection.types.includes(value)}
              onChange={() => toggle('types', value)}
              data-testid={`graph-filter-type-${value}`}
              className={`${CHIP} font-mono`}
              style={CHIP_STYLE}
            >
              {value}
              <ChipCount count={count} />
            </ToggleButton>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/**
 * Layout presets — the arithmetic behind the asset-detail column geometry.
 *
 * Worth its own suite because the interesting cases are all boundary conditions:
 * a fraction resolved against an unmeasured row, a third that would crowd the
 * player on a narrow window, and the round-trip between "apply a preset" and
 * "which preset is this?" that keeps the switcher from lying after a drag.
 */
import { describe, it, expect } from 'vitest';
import {
  availableRowWidth,
  matchPreset,
  normalizeLayoutPreset,
  resolvePersistedLayoutPreset,
  resolvePreset,
  COLLAPSED_RAIL_WIDTH,
  MAX_PANEL_FRACTION,
  PANEL_GUTTER,
  SELECTABLE_LAYOUT_PRESETS,
  type PanelGeometry,
  type PresetGeometry,
} from '../layout-presets';

/** The store's real clamp bounds, so the tests exercise shipped numbers. */
const OPTS = { rowWidth: 1626, minWidth: 280, maxWidth: 1200, defaultWidth: 320 };

describe('availableRowWidth', () => {
  it('pays for both gutters and each collapsed rail', () => {
    expect(availableRowWidth(1000, 0)).toBe(1000 - PANEL_GUTTER * 2);
    expect(availableRowWidth(1000, 1)).toBe(1000 - PANEL_GUTTER * 2 - COLLAPSED_RAIL_WIDTH);
    expect(availableRowWidth(1000, 2)).toBe(1000 - PANEL_GUTTER * 2 - COLLAPSED_RAIL_WIDTH * 2);
  });

  it('never goes negative on a degenerate row', () => {
    expect(availableRowWidth(10, 2)).toBe(0);
  });
});

describe('resolvePreset', () => {
  it('balanced opens both panels at the default width', () => {
    expect(resolvePreset('balanced', OPTS)).toEqual({
      leftPanelOpen: true,
      rightPanelOpen: true,
      leftPanelWidth: 320,
      rightPanelWidth: 320,
    });
  });

  it('theater collapses both and leaves the widths alone', () => {
    const resolved = resolvePreset('theater', OPTS)!;
    expect(resolved.leftPanelOpen).toBe(false);
    expect(resolved.rightPanelOpen).toBe(false);
    // Review finding: this used to return `defaultWidth` for both, which
    // OVERWROTE whatever the reader had dragged — so reopening a panel snapped to
    // 320 instead of restoring their size, the opposite of what the code claimed.
    // Stating no opinion is what actually retains it.
    expect(resolved.leftPanelWidth).toBeUndefined();
    expect(resolved.rightPanelWidth).toBeUndefined();
  });

  it('metadata gives the right panel a third of what is left after the rail', () => {
    const resolved = resolvePreset('metadata', OPTS)!;
    const available = availableRowWidth(OPTS.rowWidth, 1);
    expect(resolved.leftPanelOpen).toBe(false);
    expect(resolved.rightPanelOpen).toBe(true);
    expect(resolved.rightPanelWidth).toBe(Math.round(available / 3));
    // The measured case from the live environment: 1626px row -> 519px panel,
    // which the OLD 500px ceiling silently capped.
    expect(resolved.rightPanelWidth).toBe(519);
    expect(resolved.rightPanelWidth).toBeGreaterThan(500);
  });

  it('scales the third with the row instead of freezing a pixel value', () => {
    const narrow = resolvePreset('metadata', { ...OPTS, rowWidth: 1338 })!;
    const wide = resolvePreset('metadata', { ...OPTS, rowWidth: 2560 })!;
    expect(narrow.rightPanelWidth!).toBeLessThan(wide.rightPanelWidth!);
    expect(narrow.rightPanelWidth).toBe(423); // 1440px window, measured
  });

  it('keeps the fraction ceiling even when the minimum width exceeds it', () => {
    // Review finding: the clamp was max(minWidth, min(ceiling, byFraction)), so
    // whenever minWidth > ceiling the minimum won and the panel blew past the
    // cap. At 600px the ceiling is 270 but PANEL_MIN_WIDTH is 280, which put the
    // metadata panel at 47% of the row — wider than the media it sits beside.
    const rowWidth = 600;
    const resolved = resolvePreset('metadata', { ...OPTS, rowWidth })!;
    const ceiling = Math.min(OPTS.maxWidth, rowWidth * MAX_PANEL_FRACTION);

    expect(resolved.rightPanelWidth!).toBeLessThanOrEqual(Math.round(ceiling));
    expect(resolved.rightPanelWidth!).toBeLessThan(OPTS.minWidth);
  });

  it('never lets the panel out-grow the player on a wide row', () => {
    // A literal third can never exceed MAX_PANEL_FRACTION, but the ceiling is
    // what guarantees it if the fraction is ever raised.
    const resolved = resolvePreset('metadata', { ...OPTS, rowWidth: 5000 })!;
    expect(resolved.rightPanelWidth).toBeLessThanOrEqual(5000 * MAX_PANEL_FRACTION);
    expect(resolved.rightPanelWidth).toBeLessThanOrEqual(OPTS.maxWidth);
  });

  it('respects the minimum width on a narrow row', () => {
    const resolved = resolvePreset('metadata', { ...OPTS, rowWidth: 700 })!;
    expect(resolved.rightPanelWidth).toBe(OPTS.minWidth);
  });

  it('returns null rather than guessing when the row is unmeasured', () => {
    // Writing a width derived from a 0px row would persist a nonsense value.
    expect(resolvePreset('metadata', { ...OPTS, rowWidth: 0 })).toBeNull();
    // The non-fractional presets have no such dependency.
    expect(resolvePreset('balanced', { ...OPTS, rowWidth: 0 })).not.toBeNull();
    expect(resolvePreset('theater', { ...OPTS, rowWidth: 0 })).not.toBeNull();
  });

  it('returns null for custom — there is nothing to resolve', () => {
    expect(resolvePreset('custom', OPTS)).toBeNull();
  });
});

describe('matchPreset', () => {
  /**
   * A preset states an OPINION (theater has none about widths); matchPreset reads
   * the LIVE row. This fills the gaps so the two shapes are not conflated.
   */
  const live = (
    geometry: PresetGeometry,
    widths: { left?: number; right?: number } = {}
  ): PanelGeometry => ({
    leftPanelOpen: geometry.leftPanelOpen,
    rightPanelOpen: geometry.rightPanelOpen,
    leftPanelWidth: geometry.leftPanelWidth ?? widths.left ?? 320,
    rightPanelWidth: geometry.rightPanelWidth ?? widths.right ?? 320,
  });

  it('round-trips every selectable preset', () => {
    for (const preset of SELECTABLE_LAYOUT_PRESETS) {
      const resolved = resolvePreset(preset, OPTS)!;
      expect(matchPreset(live(resolved), OPTS)).toBe(preset);
    }
  });

  it('reports custom once a divider has been dragged', () => {
    const resolved = resolvePreset('metadata', OPTS)!;
    const dragged = live(resolved, { right: resolved.rightPanelWidth! - 40 });
    expect(matchPreset({ ...dragged, rightPanelWidth: resolved.rightPanelWidth! - 40 }, OPTS)).toBe(
      'custom'
    );
  });

  it('tolerates sub-pixel rounding so a resize does not read as custom', () => {
    const resolved = resolvePreset('metadata', OPTS)!;
    expect(
      matchPreset({ ...live(resolved), rightPanelWidth: resolved.rightPanelWidth! + 1 }, OPTS)
    ).toBe('metadata');
  });

  it('ignores the retained width of a COLLAPSED panel', () => {
    // Theater states no opinion about widths — it only closes the panels — so
    // whatever the reader had dragged must not decide the match, or theater would
    // read as custom purely because a hidden number differs.
    const resolved = resolvePreset('theater', OPTS)!;
    expect(resolved.leftPanelWidth).toBeUndefined();
    expect(resolved.rightPanelWidth).toBeUndefined();
    expect(matchPreset(live(resolved, { left: 999, right: 777 }), OPTS)).toBe('theater');
  });

  it('does not confuse balanced with metadata', () => {
    const balanced = resolvePreset('balanced', OPTS)!;
    expect(matchPreset(live(balanced), OPTS)).toBe('balanced');
    const metadata = resolvePreset('metadata', OPTS)!;
    expect(matchPreset(live(metadata), OPTS)).toBe('metadata');
  });
});

describe('resolvePersistedLayoutPreset', () => {
  it('reads a record with widths but no preset as custom', () => {
    // Review finding: those records predate the presets — the widths are real but
    // no preset was ever chosen, so normalizing the ABSENCE to 'balanced' had the
    // store claim a preset whose geometry it did not have.
    expect(
      resolvePersistedLayoutPreset({ leftPanelWidth: 401, rightPanelOpen: true }, 'balanced')
    ).toBe('custom');
  });

  it('keeps the store default when there is no persisted record at all', () => {
    // A first visit is not a custom layout.
    expect(resolvePersistedLayoutPreset(null, 'balanced')).toBe('balanced');
    expect(resolvePersistedLayoutPreset(undefined, 'balanced')).toBe('balanced');
  });

  it('still coerces a present-but-unknown preset onto the union', () => {
    expect(resolvePersistedLayoutPreset({ layoutPreset: 'not-a-preset' }, 'balanced')).toBe(
      'balanced'
    );
  });

  it('passes a known persisted preset through, including custom', () => {
    for (const preset of [...SELECTABLE_LAYOUT_PRESETS, 'custom'] as const) {
      expect(resolvePersistedLayoutPreset({ layoutPreset: preset }, 'balanced')).toBe(preset);
    }
  });

  it('treats an explicitly persisted undefined as no choice made', () => {
    // `{ layoutPreset: undefined }` still HAS the key, so it normalizes rather
    // than falling through to custom.
    expect(resolvePersistedLayoutPreset({ layoutPreset: undefined }, 'theater')).toBe('balanced');
  });
});

describe('normalizeLayoutPreset', () => {
  it('passes every known preset through untouched', () => {
    for (const preset of [...SELECTABLE_LAYOUT_PRESETS, 'custom'] as const) {
      expect(normalizeLayoutPreset(preset)).toBe(preset);
    }
  });

  it('falls back to balanced for anything a stale localStorage could hold', () => {
    expect(normalizeLayoutPreset('focus-player')).toBe('balanced');
    expect(normalizeLayoutPreset(undefined)).toBe('balanced');
    expect(normalizeLayoutPreset(null)).toBe('balanced');
    expect(normalizeLayoutPreset(42)).toBe('balanced');
  });
});

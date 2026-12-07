/**
 * Which bars get mounted, and in what order.
 *
 * The budget cut is the interesting part: with ten slots and a chatty asset, WHICH
 * ten is a product decision, and getting it wrong shows up as "the lane I care
 * about vanished" rather than as an error.
 */
import { describe, it, expect } from 'vitest';
import {
  MARKER_BAR_MOUNT_BUDGET,
  isMarkerBarWanted,
  selectMarkerBars,
} from '../markerBarSelection';
import { BUILTIN_MARKER_PALETTES } from '@/config/marker-tokens';
import type { MarkerBar } from '@/features/asset-detail/api/segments';

const palette = BUILTIN_MARKER_PALETTES.dark;

function bar(over: Partial<MarkerBar> = {}): MarkerBar {
  const namespace = over.namespace ?? 'audio.transcript';
  const alias = over.alias ?? 'production';
  return {
    id: `${namespace}:${alias}`,
    namespace,
    alias,
    visibilityKey: namespace,
    label: 'Transcript',
    group: 'audio',
    order: 1,
    colorToken: 'speech',
    colorHue: null,
    colorOverride: null,
    markerCount: 10,
    flattenedCount: 0,
    editable: false,
    editEndpoint: null,
    defaultVisible: alias === 'production',
    ...over,
  } as MarkerBar;
}

const opts = (over: Partial<Parameters<typeof selectMarkerBars>[1]> = {}) => ({
  palette,
  hiddenLanes: [],
  candidateLanes: [],
  ...over,
});

describe('isMarkerBarWanted', () => {
  it('wants a production bar by default', () => {
    expect(isMarkerBarWanted(bar(), [], [])).toBe(true);
  });

  it('does NOT want a candidate bar until opted in', () => {
    // Candidate is opt-in, not a fallback: a draft must never silently read as
    // approved content.
    const candidate = bar({ alias: 'candidate' });
    expect(isMarkerBarWanted(candidate, [], [])).toBe(false);
    expect(isMarkerBarWanted(candidate, [], ['audio.transcript'])).toBe(true);
  });

  it('keys the candidate opt-in on the NAMESPACE, not the visibility key', () => {
    // A lane's split bars share one alias decision; opting in per level would let
    // one level show approved content while another showed a draft.
    const split = bar({
      alias: 'candidate',
      namespace: 'structure.shots',
      visibilityKey: 'structure.shots:wide',
    });
    expect(isMarkerBarWanted(split, [], ['structure.shots'])).toBe(true);
  });

  it('respects a hidden visibility key', () => {
    expect(isMarkerBarWanted(bar(), ['audio.transcript'], [])).toBe(false);
  });

  it('hides a split bar by its own key, not its namespace', () => {
    const split = bar({ visibilityKey: 'structure.shots:wide' });
    expect(isMarkerBarWanted(split, ['structure.shots:wide'], [])).toBe(false);
    // Hiding one level must not hide its siblings.
    expect(isMarkerBarWanted(split, ['structure.shots:close'], [])).toBe(true);
  });

  it('hiding beats opting in', () => {
    // The 👁 is the more specific, more recent gesture.
    const candidate = bar({ alias: 'candidate' });
    expect(isMarkerBarWanted(candidate, ['audio.transcript'], ['audio.transcript'])).toBe(false);
  });
});

describe('selectMarkerBars — colour', () => {
  it('resolves the token to a concrete colour', () => {
    // Konva cannot read a CSS custom property, and the registry bakes the colour
    // into the track at creation.
    const [spec] = selectMarkerBars([bar()], opts()).specs;
    expect(spec.color).toBe(palette.speech.base);
    expect(spec.color).toMatch(/^#[0-9a-f]{6}$/);
  });

  it('indexes the hue when the server sends one', () => {
    const [spec] = selectMarkerBars([bar({ colorHue: 2 })], opts()).specs;
    expect(spec.color).toBe(palette.speech.hues[2]);
  });

  it('lets an explicit override win', () => {
    const [spec] = selectMarkerBars([bar({ colorOverride: '#abcdef' })], opts()).specs;
    expect(spec.color).toBe('#abcdef');
  });

  it('degrades an unknown token rather than painting nothing', () => {
    const [spec] = selectMarkerBars([bar({ colorToken: 'from-the-future' })], opts()).specs;
    expect(spec.color).toBe(palette.neutral.base);
  });

  it('gives a candidate the same colour as its production sibling', () => {
    // A different colour would read as "different lane"; the intent is "same
    // lane, unapproved state".
    const { specs } = selectMarkerBars(
      [bar(), bar({ alias: 'candidate' })],
      opts({ candidateLanes: ['audio.transcript'] })
    );
    expect(specs).toHaveLength(2);
    expect(specs[0].color).toBe(specs[1].color);
  });

  it('repaints when the palette changes', () => {
    const dark = selectMarkerBars([bar()], opts()).specs[0];
    const light = selectMarkerBars([bar()], opts({ palette: BUILTIN_MARKER_PALETTES.light }))
      .specs[0];
    expect(light.color).not.toBe(dark.color);
  });
});

describe('selectMarkerBars — the mount budget', () => {
  const many = (n: number) =>
    Array.from({ length: n }, (_, i) =>
      bar({ namespace: `ns.${String(i).padStart(2, '0')}`, order: i })
    );

  it('mounts everything when it fits', () => {
    const { specs, deferred } = selectMarkerBars(many(4), opts());
    expect(specs).toHaveLength(4);
    expect(deferred).toEqual([]);
  });

  it('caps at the budget and defers the rest', () => {
    const { specs, deferred } = selectMarkerBars(many(15), opts());
    expect(specs).toHaveLength(MARKER_BAR_MOUNT_BUDGET);
    expect(deferred).toHaveLength(15 - MARKER_BAR_MOUNT_BUDGET);
  });

  it('keeps the server order, so the cut is meaningful', () => {
    // The server sorts by (groupOrder, group, order, namespace, alias). Re-sorting
    // here would make the cut arbitrary.
    const { specs } = selectMarkerBars(many(15), opts());
    expect(specs.map((s) => s.id)).toEqual(
      many(15)
        .slice(0, 10)
        .map((b) => b.id)
    );
  });

  it('reports what it deferred rather than dropping it silently', () => {
    // A cap the user cannot see is indistinguishable from missing data.
    const { deferred } = selectMarkerBars(many(12), opts());
    expect(deferred.map((b) => b.namespace)).toEqual(['ns.10', 'ns.11']);
  });

  it('does not spend budget on a bar the user hid', () => {
    // The point of not mounting hidden bars: a slot freed is a lane the user
    // actually wants.
    const bars = many(11);
    const { specs, deferred } = selectMarkerBars(bars, opts({ hiddenLanes: ['ns.00', 'ns.01'] }));
    expect(specs).toHaveLength(9);
    expect(deferred).toEqual([]);
    expect(specs.map((s) => s.id)).not.toContain(bars[0].id);
  });

  it('does not spend budget on a candidate nobody opted into', () => {
    const bars = [...many(10), bar({ alias: 'candidate', namespace: 'ns.99' })];
    const { specs, hidden } = selectMarkerBars(bars, opts());
    expect(specs).toHaveLength(10);
    expect(hidden.map((b) => b.namespace)).toEqual(['ns.99']);
  });

  it('honours an explicit budget', () => {
    expect(selectMarkerBars(many(5), opts({ budget: 2 })).specs).toHaveLength(2);
  });

  it('mounts nothing at a zero budget without throwing', () => {
    const { specs, deferred } = selectMarkerBars(many(3), opts({ budget: 0 }));
    expect(specs).toEqual([]);
    expect(deferred).toHaveLength(3);
  });

  it('clamps a nonsense budget instead of mounting everything or nothing', () => {
    for (const budget of [-5, NaN, 2.7]) {
      const { specs } = selectMarkerBars(many(5), opts({ budget }));
      expect(specs.length).toBeGreaterThanOrEqual(0);
      expect(specs.length).toBeLessThanOrEqual(5);
      expect(Number.isInteger(specs.length)).toBe(true);
    }
  });

  it('handles an empty bar list', () => {
    expect(selectMarkerBars([], opts())).toEqual({
      specs: [],
      deferred: [],
      hidden: [],
      hintRevealedHidden: false,
    });
  });

  it('partitions every input bar into exactly one bucket', () => {
    const bars = [
      ...many(12),
      bar({ alias: 'candidate', namespace: 'ns.98' }),
      bar({ namespace: 'ns.97', visibilityKey: 'ns.97' }),
    ];
    const { specs, deferred, hidden } = selectMarkerBars(bars, opts({ hiddenLanes: ['ns.97'] }));
    expect(specs.length + deferred.length + hidden.length).toBe(bars.length);
  });

  it('carries the server label through untouched', () => {
    const [spec] = selectMarkerBars([bar({ label: 'Speaker turns' })], opts()).specs;
    expect(spec.label).toBe('Speaker turns');
  });

  it('marks everything it mounts as visible', () => {
    // Nothing is mounted hidden — see the module docstring.
    const { specs } = selectMarkerBars(many(5), opts());
    expect(specs.every((s) => s.visible)).toBe(true);
  });
});

describe('candidate bars are marked provisional', () => {
  it('flags a candidate spec and not a production one', () => {
    const specs = selectMarkerBars([bar(), bar({ alias: 'candidate' })], {
      palette,
      hiddenLanes: [],
      candidateLanes: ['audio.transcript'],
    }).specs;

    const byId = new Map(specs.map((s) => [s.id, s]));
    expect(byId.get('audio.transcript:production')?.provisional).toBeFalsy();
    expect(byId.get('audio.transcript:candidate')?.provisional).toBe(true);
  });

  it('gives the candidate the SAME colour as its production sibling', () => {
    // token and hue are shared; the provisional treatment is what
    // distinguishes them, and it is applied downstream in the registry so this
    // stays the lane's real identity.
    const specs = selectMarkerBars([bar(), bar({ alias: 'candidate' })], {
      palette,
      hiddenLanes: [],
      candidateLanes: ['audio.transcript'],
    }).specs;

    expect(specs[0].color).toBe(specs[1].color);
  });
});

describe('laneHint', () => {
  const hinted = bar({
    id: 'hinted',
    namespace: 'editorial.stories',
    visibilityKey: 'editorial.stories',
  });

  it('mounts the hinted production bar even when the budget is full', () => {
    const filler = Array.from({ length: 3 }, (_, i) =>
      bar({ id: `b${i}`, namespace: `lane.${i}`, visibilityKey: `lane.${i}` })
    );
    const result = selectMarkerBars([...filler, hinted], {
      ...opts(),
      budget: 2,
      laneHint: 'editorial.stories',
    });
    expect(result.specs.map((s) => s.id)).toEqual(['b0', 'b1', 'hinted']);
    expect(result.deferred.map((b) => b.id)).toEqual(['b2']);
    expect(result.hintRevealedHidden).toBe(false);
  });

  it('shows a hinted bar the user hid, and says so, without touching the preference', () => {
    const hiddenLanes = ['editorial.stories'];
    const result = selectMarkerBars([hinted], {
      ...opts(),
      hiddenLanes,
      laneHint: 'editorial.stories',
    });
    expect(result.specs.map((s) => s.id)).toEqual(['hinted']);
    expect(result.hidden).toEqual([]);
    expect(result.hintRevealedHidden).toBe(true);
    expect(hiddenLanes).toEqual(['editorial.stories']); // the saved preference is untouched
  });

  it('never reveals candidate content the user has not opted into', () => {
    const candidate = bar({
      id: 'cand',
      namespace: 'editorial.stories',
      visibilityKey: 'editorial.stories',
      alias: 'candidate',
    });
    const result = selectMarkerBars([candidate], { ...opts(), laneHint: 'editorial.stories' });
    expect(result.specs).toEqual([]);
    expect(result.hidden.map((b) => b.id)).toEqual(['cand']);
  });

  it('mounts nothing for a lane the asset does not have', () => {
    const result = selectMarkerBars([bar()], { ...opts(), laneHint: 'no.such.lane' });
    expect(result.specs.map((s) => s.id)).toEqual([bar().id]);
    expect(result.hintRevealedHidden).toBe(false);
  });
});

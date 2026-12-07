/**
 * The one marker-colour mapper.
 *
 * What matters here is not that a token maps to a hex — it is that EVERY marker
 * surface goes through this function, so the resolution ORDER and the
 * degradation behaviour are the contract. The two surfaces this replaced derived
 * colour independently (`lane.record?.color || laneColor(ns)`, duplicated in the
 * tab and the player overlay), which is what let them disagree.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import {
  markerEntityHueIndex,
  normalizeMarkerToken,
  provisionalMarkerColor,
  resetMarkerColorWarnings,
  resolveEntityMarkerColor,
  resolveMarkerColor,
} from '../marker-colors';
import { BUILTIN_MARKER_PALETTES, type MarkerTokenPalette } from '../marker-tokens';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() },
}));
const { logger } = await import('@/utils/logger');

const DARK = BUILTIN_MARKER_PALETTES.dark;
const LIGHT = BUILTIN_MARKER_PALETTES.light;

beforeEach(() => {
  resetMarkerColorWarnings();
  vi.mocked(logger.warn).mockClear();
});
afterEach(() => {
  vi.mocked(logger.warn).mockClear();
});

describe('resolveMarkerColor — resolution order', () => {
  it('returns the token base when no hue or override is given', () => {
    expect(resolveMarkerColor({ colorToken: 'speech' }, DARK)).toBe(DARK.speech.base);
    expect(resolveMarkerColor({ colorToken: 'compliance' }, DARK)).toBe(DARK.compliance.base);
  });

  it('indexes the token hues when a hue is given', () => {
    expect(resolveMarkerColor({ colorToken: 'people', colorHue: 0 }, DARK)).toBe(
      DARK.people.hues[0]
    );
    expect(resolveMarkerColor({ colorToken: 'people', colorHue: 3 }, DARK)).toBe(
      DARK.people.hues[3]
    );
  });

  it('lets an explicit override beat both', () => {
    // The escape hatch for a namespace with a brand or house convention colour
    // that no token expresses.
    const color = resolveMarkerColor(
      { colorToken: 'speech', colorHue: 2, colorOverride: '#abcdef' },
      DARK
    );
    expect(color).toBe('#abcdef');
  });

  it('ignores a blank override rather than painting empty string', () => {
    // A cleared field in the admin editor arrives as '' or whitespace; treating
    // it literally would set `fill: ''`.
    expect(resolveMarkerColor({ colorToken: 'audio', colorOverride: '' }, DARK)).toBe(
      DARK.audio.base
    );
    expect(resolveMarkerColor({ colorToken: 'audio', colorOverride: '   ' }, DARK)).toBe(
      DARK.audio.base
    );
    expect(resolveMarkerColor({ colorToken: 'audio', colorOverride: null }, DARK)).toBe(
      DARK.audio.base
    );
  });

  it('trims an override', () => {
    expect(resolveMarkerColor({ colorOverride: '  #123456 ' }, DARK)).toBe('#123456');
  });
});

describe('resolveMarkerColor — hue indexing', () => {
  it('wraps past the end of the ramp', () => {
    const n = DARK.shots.hues.length;
    expect(resolveMarkerColor({ colorToken: 'shots', colorHue: n }, DARK)).toBe(DARK.shots.hues[0]);
    expect(resolveMarkerColor({ colorToken: 'shots', colorHue: n + 2 }, DARK)).toBe(
      DARK.shots.hues[2]
    );
  });

  it('wraps negative indices instead of returning undefined', () => {
    // A caller computing an index arithmetically, or a server sending -1, must
    // not put `undefined` into a canvas fill.
    const n = DARK.shots.hues.length;
    expect(resolveMarkerColor({ colorToken: 'shots', colorHue: -1 }, DARK)).toBe(
      DARK.shots.hues[n - 1]
    );
    expect(resolveMarkerColor({ colorToken: 'shots', colorHue: -n }, DARK)).toBe(
      DARK.shots.hues[0]
    );
  });

  it('floors a non-integer hue', () => {
    expect(resolveMarkerColor({ colorToken: 'text', colorHue: 1.9 }, DARK)).toBe(DARK.text.hues[1]);
  });

  it('falls back to base for a non-finite hue', () => {
    for (const hue of [NaN, Infinity, -Infinity]) {
      expect(resolveMarkerColor({ colorToken: 'text', colorHue: hue }, DARK)).toBe(DARK.text.base);
    }
  });

  it('treats a null hue as absent', () => {
    expect(resolveMarkerColor({ colorToken: 'objects', colorHue: null }, DARK)).toBe(
      DARK.objects.base
    );
  });

  it('always returns a real colour for every token and a wide hue range', () => {
    // The property that actually matters downstream: nothing can ever hand a
    // canvas an undefined fill.
    for (const palette of [DARK, LIGHT]) {
      for (const token of Object.keys(palette)) {
        for (let hue = -25; hue <= 25; hue += 1) {
          const color = resolveMarkerColor({ colorToken: token, colorHue: hue }, palette);
          expect(color).toMatch(/^#[0-9a-f]{6}$/);
        }
      }
    }
  });
});

describe('resolveMarkerColor — unknown tokens', () => {
  it('degrades an unknown token to neutral', () => {
    // Expected, not exceptional: the service deploys independently and may be
    // ahead of this client.
    expect(resolveMarkerColor({ colorToken: 'quantum-flux' }, DARK)).toBe(DARK.neutral.base);
  });

  it('still honours the hue index on the fallback token', () => {
    expect(resolveMarkerColor({ colorToken: 'nope', colorHue: 1 }, DARK)).toBe(
      DARK.neutral.hues[1]
    );
  });

  it('treats a missing token as neutral without warning', () => {
    // Absent is not the same as wrong — a lane read that predates the bars
    // projection simply carries no token.
    expect(resolveMarkerColor({}, DARK)).toBe(DARK.neutral.base);
    expect(resolveMarkerColor({ colorToken: null }, DARK)).toBe(DARK.neutral.base);
    expect(resolveMarkerColor({ colorToken: '' }, DARK)).toBe(DARK.neutral.base);
    expect(logger.warn).not.toHaveBeenCalled();
  });

  it('warns ONCE per unknown token, not once per marker', () => {
    // A per-call warn on a 3000-cue transcript lane is a log flood, which is its
    // own incident.
    for (let i = 0; i < 500; i += 1) {
      resolveMarkerColor({ colorToken: 'mystery' }, DARK);
    }
    expect(logger.warn).toHaveBeenCalledTimes(1);
    expect(vi.mocked(logger.warn).mock.calls[0][0]).toContain('mystery');
  });

  it('still surfaces a second, different unknown token', () => {
    resolveMarkerColor({ colorToken: 'alpha' }, DARK);
    resolveMarkerColor({ colorToken: 'beta' }, DARK);
    resolveMarkerColor({ colorToken: 'alpha' }, DARK);
    expect(logger.warn).toHaveBeenCalledTimes(2);
  });

  it('stops remembering unknown tokens past its cap', () => {
    // A malfunctioning writer emitting a unique token per marker must not grow
    // an unbounded Set in a long-lived tab — that is the leak class this whole
    // effort is about.
    for (let i = 0; i < 400; i += 1) {
      normalizeMarkerToken(`token-${i}`);
    }
    expect(vi.mocked(logger.warn).mock.calls.length).toBeLessThanOrEqual(50);
  });
});

describe('resolveMarkerColor — theme switching', () => {
  it('returns a different colour for the same spec under another palette', () => {
    const spec = { colorToken: 'speech', colorHue: 1 } as const;
    expect(resolveMarkerColor(spec, LIGHT)).not.toBe(resolveMarkerColor(spec, DARK));
  });

  it('keeps a spec resolving within its own token across modes', () => {
    for (const token of Object.keys(DARK)) {
      const spec = { colorToken: token, colorHue: 1 };
      expect(LIGHT[token as keyof MarkerTokenPalette].hues).toContain(
        resolveMarkerColor(spec, LIGHT)
      );
      expect(DARK[token as keyof MarkerTokenPalette].hues).toContain(
        resolveMarkerColor(spec, DARK)
      );
    }
  });
});

describe('resolveMarkerColor — degenerate palettes', () => {
  it('falls back to neutral when a palette lacks the token', () => {
    // Only reachable via a hand-built partial, but returning undefined here
    // would paint an invisible marker.
    const partial = { neutral: DARK.neutral } as unknown as MarkerTokenPalette;
    expect(resolveMarkerColor({ colorToken: 'speech' }, partial)).toBe(DARK.neutral.base);
  });

  it('falls back to base when the token ramp is empty', () => {
    const emptyRamp = {
      ...DARK,
      speech: { base: '#111111', hues: [] },
    } as unknown as MarkerTokenPalette;
    expect(resolveMarkerColor({ colorToken: 'speech', colorHue: 2 }, emptyRamp)).toBe('#111111');
  });
});

describe('normalizeMarkerToken', () => {
  it('passes through a known token unchanged', () => {
    expect(normalizeMarkerToken('people')).toBe('people');
  });

  it('is case sensitive — the wire contract is lowercase', () => {
    // Accepting 'People' would hide a real producer bug behind a silent coercion.
    expect(normalizeMarkerToken('People')).toBe('neutral');
  });

  it('rejects non-string values', () => {
    for (const value of [7, {}, [], true]) {
      expect(normalizeMarkerToken(value)).toBe('neutral');
    }
  });
});

describe('markerEntityHueIndex — per-entity colour', () => {
  it('is stable for the same entity', () => {
    // The whole requirement. A colour that changed between two page loads would be
    // worse than no colour, because a reader would trust it.
    const first = markerEntityHueIndex('person-42');
    for (let i = 0; i < 5; i += 1) expect(markerEntityHueIndex('person-42')).toBe(first);
  });

  it('is case- and whitespace-insensitive', () => {
    expect(markerEntityHueIndex('  Person-42 ')).toBe(markerEntityHueIndex('person-42'));
  });

  it('separates different entities', () => {
    const indices = new Set(
      ['person-1', 'person-2', 'person-3', 'speaker_0', 'speaker_1'].map(markerEntityHueIndex)
    );
    expect(indices.size).toBe(5);
  });

  it('is a non-negative integer, so the mapper never has to wrap a negative', () => {
    for (const key of ['a', 'zzzz', 'person-9999', '\u00e9t\u00e9']) {
      const index = markerEntityHueIndex(key);
      expect(Number.isInteger(index)).toBe(true);
      expect(index).toBeGreaterThanOrEqual(0);
    }
  });

  it('handles an empty key without throwing', () => {
    expect(Number.isInteger(markerEntityHueIndex(''))).toBe(true);
  });

  it('spreads a realistic cast across the whole ramp', () => {
    // A hash that collapsed onto two slots would defeat the point. Measured, not
    // assumed: 24 people over the `people` token's ramp.
    const hues = DARK.people.hues;
    const used = new Set(
      Array.from({ length: 24 }, (_, i) => markerEntityHueIndex(`person-${i}`) % hues.length)
    );
    expect(used.size).toBe(hues.length);
  });
});

describe('resolveEntityMarkerColor', () => {
  it('paints one entity the same colour on every call', () => {
    const a = resolveEntityMarkerColor({ colorToken: 'people' }, DARK, 'person-7');
    const b = resolveEntityMarkerColor({ colorToken: 'people' }, DARK, 'person-7');
    expect(a).toBe(b);
    expect(DARK.people.hues).toContain(a);
  });

  it('paints two entities differently within one lane', () => {
    const a = resolveEntityMarkerColor({ colorToken: 'people' }, DARK, 'person-1');
    const b = resolveEntityMarkerColor({ colorToken: 'people' }, DARK, 'person-2');
    expect(a).not.toBe(b);
  });

  it('gives one entity the same hue SLOT across lanes', () => {
    // What "no coordination" buys. Modelled as two DIFFERENT lanes that happen to
    // share a colour token — a faces lane and a speaker-turns lane both carrying
    // `people` — so the assertion is about the entity key deciding the slot, not
    // about calling one function twice with identical arguments.
    const facesLane = { colorToken: 'people', colorOverride: null } as const;
    const turnsLane = { colorToken: 'people', colorOverride: null } as const;
    const faces = resolveEntityMarkerColor(facesLane, DARK, 'person-7');
    const turns = resolveEntityMarkerColor(turnsLane, DARK, 'person-7');
    expect(faces).toBe(turns);
    // …and a different person in the same pair of lanes does NOT collide, which is
    // what makes the agreement meaningful rather than a constant.
    const other = resolveEntityMarkerColor(turnsLane, DARK, 'person-8');
    expect(other).not.toBe(faces);

    // Across DIFFERENT tokens the slot agrees but the colour does not — deliberate,
    // because the token IS the lane's identity and an entity must not override it.
    const speech = resolveEntityMarkerColor({ colorToken: 'speech' }, DARK, 'person-7');
    const slot = markerEntityHueIndex('person-7');
    expect(speech).toBe(DARK.speech.hues[slot % DARK.speech.hues.length]);
    expect(faces).toBe(DARK.people.hues[slot % DARK.people.hues.length]);
  });

  it('falls back to the lane identity colour with no entity key', () => {
    // An unidentified face must not be painted a colour hashed from ''.
    for (const key of [null, undefined, '', '   ']) {
      expect(resolveEntityMarkerColor({ colorToken: 'people' }, DARK, key)).toBe(DARK.people.base);
    }
  });

  it('still lets an explicit override win', () => {
    expect(
      resolveEntityMarkerColor({ colorToken: 'people', colorOverride: '#ff00ff' }, DARK, 'person-7')
    ).toBe('#ff00ff');
  });

  it('ignores any hue already on the spec — the entity decides', () => {
    const withHue = resolveEntityMarkerColor(
      { colorToken: 'people', colorHue: 0 },
      DARK,
      'person-7'
    );
    expect(withHue).toBe(resolveEntityMarkerColor({ colorToken: 'people' }, DARK, 'person-7'));
  });

  it('repaints with the mode when the theme switches', () => {
    const dark = resolveEntityMarkerColor({ colorToken: 'people' }, DARK, 'person-7');
    const light = resolveEntityMarkerColor({ colorToken: 'people' }, LIGHT, 'person-7');
    expect(dark).not.toBe(light);
    // Same SLOT in both, which is what keeps the identity readable across a switch.
    const slot = markerEntityHueIndex('person-7');
    expect(light).toBe(LIGHT.people.hues[slot % LIGHT.people.hues.length]);
  });

  it('degrades to the token base on a palette with no hues', () => {
    const emptyRamp = {
      ...DARK,
      speech: { base: '#111111', hues: [] },
    } as unknown as MarkerTokenPalette;
    expect(resolveEntityMarkerColor({ colorToken: 'speech' }, emptyRamp, 'person-7')).toBe(
      '#111111'
    );
  });
});

describe('resolveMarkerColor — an override must be paintable', () => {
  /**
   * This is a REGRESSION, not a hypothetical. The platform seeds its segment
   * namespaces with `color: "sky" | "violet" | "amber"` — design-palette names,
   * not CSS colours (see backend system_namespace_seeder). The marker-bar
   * projection used to pass that field through as `colorOverride`, and the value
   * goes straight into a style attribute and into the player's `markerColor`. So
   * `background-color: sky` painted NOTHING: the lane's markers went invisible
   * while every count, label and click target stayed correct.
   *
   * Verified in a browser against a dev environment: the style rules were present and
   * correct (`{id: <trackId>, style: {markerColor: "sky"}}`) and every marker
   * rectangle computed to `rgba(0, 0, 0, 0)`.
   *
   * The projection no longer maps the badging field (`resolve_color_override` in
   * `marker_bars.py`, gated by its own test). These cases stay because the guard
   * now covers a different source: operator- and tenant-authored overrides, and
   * an older deployed service still sending the old mapping.
   */
  it('ignores a design-palette NAME and falls back to the token', () => {
    for (const name of ['sky', 'violet', 'amber']) {
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: name }, DARK)).toBe(
        DARK.speech.base
      );
    }
  });

  it('still honours a hex override', () => {
    expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: '#ff00ff' }, DARK)).toBe(
      '#ff00ff'
    );
    expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: '#f0f' }, DARK)).toBe('#f0f');
    expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: '#ff00ff80' }, DARK)).toBe(
      '#ff00ff80'
    );
  });

  it('still honours a colour function', () => {
    for (const value of ['rgb(255 0 255)', 'rgba(255,0,255,0.5)', 'hsl(300 100% 50%)']) {
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: value }, DARK)).toBe(value);
    }
  });

  it('honours a real CSS named colour where the engine can tell', () => {
    // `teal` IS a CSS colour; `sky` is not. That distinction is what
    // `CSS.supports` gets right and a hand-written list would not — so the
    // browser path is exercised by stubbing it rather than by assuming the test
    // environment has it.
    const supports = vi.fn((_prop: string, value: string) => value !== 'sky');
    vi.stubGlobal('CSS', { supports });
    try {
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: 'teal' }, DARK)).toBe(
        'teal'
      );
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: 'sky' }, DARK)).toBe(
        DARK.speech.base
      );
      expect(supports).toHaveBeenCalledWith('color', 'teal');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('degrades a named colour to the token when the engine cannot tell', () => {
    // The documented fallback (jsdom, SSR): the syntax check is narrower than
    // `CSS.supports` on purpose. A named colour becomes the token's colour —
    // a VISIBLE lane — rather than an unpaintable value.
    vi.stubGlobal('CSS', undefined);
    try {
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: 'teal' }, DARK)).toBe(
        DARK.speech.base
      );
      // Hex and functions still pass, which is what keeps the fallback usable.
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: '#abcdef' }, DARK)).toBe(
        '#abcdef'
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('survives an engine whose CSS.supports throws', () => {
    vi.stubGlobal('CSS', {
      supports: () => {
        throw new Error('nope');
      },
    });
    try {
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: '#abcdef' }, DARK)).toBe(
        '#abcdef'
      );
      expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: 'sky' }, DARK)).toBe(
        DARK.speech.base
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('falls back to the HUE, not just the base, when one was requested', () => {
    // An unpaintable override must not also cost the marker its hue.
    expect(
      resolveMarkerColor({ colorToken: 'people', colorHue: 1, colorOverride: 'sky' }, DARK)
    ).toBe(DARK.people.hues[1]);
  });

  it('warns once per bad value, not once per marker', () => {
    // A 3000-cue transcript would otherwise emit 3000 identical lines.
    for (let i = 0; i < 50; i += 1) {
      resolveMarkerColor({ colorToken: 'speech', colorOverride: 'sky' }, DARK);
    }
    expect(vi.mocked(logger.warn)).toHaveBeenCalledTimes(1);

    resolveMarkerColor({ colorToken: 'speech', colorOverride: 'amber' }, DARK);
    expect(vi.mocked(logger.warn)).toHaveBeenCalledTimes(2);
  });

  it('names the offending value so the record can be fixed', () => {
    resolveMarkerColor({ colorToken: 'speech', colorOverride: 'sky' }, DARK);
    expect(vi.mocked(logger.warn).mock.calls[0][0]).toContain('sky');
  });

  it('treats a blank override as absent, with no warning', () => {
    expect(resolveMarkerColor({ colorToken: 'speech', colorOverride: '   ' }, DARK)).toBe(
      DARK.speech.base
    );
    expect(vi.mocked(logger.warn)).not.toHaveBeenCalled();
  });

  it('applies the same rule through the entity resolver', () => {
    const entity = resolveEntityMarkerColor(
      { colorToken: 'people', colorOverride: 'amber' },
      DARK,
      'person-7'
    );
    expect(DARK.people.hues).toContain(entity);
  });
});

describe('provisionalMarkerColor — the candidate treatment', () => {
  it('keeps the hue and only ghosts it', () => {
    // A candidate shares its production sibling's token AND hue, so the
    // treatment must not shift the colour — only its strength. A different hue
    // would read as a different lane.
    expect(provisionalMarkerColor('rgb(13, 104, 158)')).toBe('rgba(13, 104, 158, 0.45)');
  });

  it('accepts the hex forms the palette actually returns', () => {
    expect(provisionalMarkerColor('#0d689e')).toBe('rgba(13, 104, 158, 0.45)');
    expect(provisionalMarkerColor('#abc')).toBe('rgba(170, 187, 204, 0.45)');
  });

  it('re-ghosts an already-rgba colour instead of compounding it', () => {
    // Idempotent in effect: a repaint must not fade a lane further each time.
    expect(provisionalMarkerColor('rgba(13, 104, 158, 0.45)')).toBe('rgba(13, 104, 158, 0.45)');
  });

  it('produces a value distinguishable from the production colour', () => {
    // The whole point. Before this, a candidate bar painted the identical string.
    const production = 'rgb(20, 168, 253)';
    expect(provisionalMarkerColor(production)).not.toBe(production);
  });

  it('leaves a colour it cannot decompose alone', () => {
    // Better full-strength than approximated: a wrong triplet silently repaints a
    // lane, and the caller has already fallen back to get here.
    expect(provisionalMarkerColor('oklch(0.7 0.1 200)')).toBe('oklch(0.7 0.1 200)');
    expect(provisionalMarkerColor('rebeccapurple')).toBe('rebeccapurple');
  });

  it('rejects out-of-range channels rather than clamping them', () => {
    expect(provisionalMarkerColor('rgb(300, 0, 0)')).toBe('rgb(300, 0, 0)');
  });
});

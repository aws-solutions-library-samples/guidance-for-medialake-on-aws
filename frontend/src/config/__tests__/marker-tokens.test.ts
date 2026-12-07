/**
 * Marker token palette invariants — the honest replacement for a docstring.
 *
 * The palette this superseded (`lane-palettes.ts`) claimed in prose that it had
 * been "machine-validated, not eyeballed", quoting specific delta-E figures and
 * instructing the reader to "re-run the validator before changing any hex". No
 * validator existed anywhere in the repo. The claim was worse than no claim: it
 * told the next author a safety net was there.
 *
 * So this file measures what it asserts, and `marker-tokens.ts` documents only
 * what this file checks:
 *
 * - **base separation** — every token's identity colour is tellable from every
 *   other token's. Two lanes that cannot be distinguished are the failure the
 *   whole categorical-colour exercise exists to prevent.
 * - **hue separation within a token** — the hues inside one token carry level
 *   values and per-entity colour, so they have to separate from each
 *   other too, not just from other tokens.
 * - **contrast against the marker-bar surface** — WCAG 1.4.11 non-text contrast.
 *   A marker is a filled shape, not text, so 3:1 is the applicable floor.
 * - **cross-mode structure** — a hue INDEX must mean the same instance in light
 *   and dark, or a level changes identity on a mode switch.
 *
 * Metrics are CIE76 delta-E over CIE Lab, and WCAG relative luminance. CIE76 is
 * used rather than CIEDE2000 deliberately: it is short enough to read and audit
 * in-place, and it UNDERSTATES separation for saturated pairs, so passing it is
 * the conservative result.
 *
 * Built-ins only. Runtime-authored themes may violate all of this by decision.
 */
import { describe, it, expect } from 'vitest';
import {
  BUILTIN_MARKER_PALETTES,
  MARKER_BAR_SURFACES,
  MARKER_COLOR_TOKENS,
  MARKER_PALETTE_FLOORS,
  resolveMarkerPalette,
  AUTO_MARKER_TOKENS,
  fnv1a,
  laneKind,
  markerTokenForNamespace,
  isMarkerColorToken,
  builtinMarkerPalette,
} from '../marker-tokens';

const MODES = ['light', 'dark'] as const;
const HEX = /^#[0-9a-f]{6}$/;

// Colour metrics

function channels(hex: string): [number, number, number] {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as [number, number, number];
}

/** sRGB 8-bit → linear-light. */
function linearize(c: number): number {
  const s = c / 255;
  return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
}

/** WCAG relative luminance. */
function luminance(hex: string): number {
  const [r, g, b] = channels(hex).map(linearize);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio, 1..21. */
function contrastRatio(a: string, b: string): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** CIE Lab under D65, via linear sRGB → XYZ. */
function toLab(hex: string): [number, number, number] {
  const [r, g, b] = channels(hex).map(linearize);
  const x = (r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047;
  const y = r * 0.2126 + g * 0.7152 + b * 0.0722;
  const z = (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883;
  const f = (t: number) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116);
  const [fx, fy, fz] = [f(x), f(y), f(z)];
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}

/** CIE76 colour difference. */
function deltaE(a: string, b: string): number {
  const [l1, a1, b1] = toLab(a);
  const [l2, a2, b2] = toLab(b);
  return Math.hypot(l1 - l2, a1 - a2, b1 - b2);
}

describe('marker token palette structure', () => {
  it.each(MODES)('%s: every token is present', (mode) => {
    const palette = BUILTIN_MARKER_PALETTES[mode];
    for (const token of MARKER_COLOR_TOKENS) {
      expect(palette[token], `missing token ${token}`).toBeDefined();
    }
    // No EXTRA keys either: a stray key would be a token the union does not
    // know, so nothing could ever resolve to it.
    expect(Object.keys(palette).sort()).toEqual([...MARKER_COLOR_TOKENS].sort());
  });

  it.each(MODES)('%s: every colour is an opaque 6-digit hex', (mode) => {
    for (const token of MARKER_COLOR_TOKENS) {
      const { base, hues } = BUILTIN_MARKER_PALETTES[mode][token];
      expect(base, `${token}.base`).toMatch(HEX);
      for (const hue of hues) expect(hue, `${token}.hues`).toMatch(HEX);
    }
  });

  it.each(MODES)('%s: every token has a non-empty hue ramp', (mode) => {
    // An empty ramp makes `hues[i]` undefined, and `undefined` as a canvas fill
    // is an invisible marker rather than a visible error.
    for (const token of MARKER_COLOR_TOKENS) {
      expect(BUILTIN_MARKER_PALETTES[mode][token].hues.length).toBeGreaterThan(0);
    }
  });

  it('gives people the largest ramp — it is a cast list, not a shade scale', () => {
    for (const mode of MODES) {
      const people = BUILTIN_MARKER_PALETTES[mode].people.hues.length;
      for (const token of MARKER_COLOR_TOKENS) {
        if (token === 'people') continue;
        expect(people).toBeGreaterThanOrEqual(BUILTIN_MARKER_PALETTES[mode][token].hues.length);
      }
    }
  });
});

describe('marker token palette separation', () => {
  it.each(MODES)('%s: token base colours are mutually distinguishable', (mode) => {
    const palette = BUILTIN_MARKER_PALETTES[mode];
    const failures: string[] = [];
    for (let i = 0; i < MARKER_COLOR_TOKENS.length; i += 1) {
      for (let j = i + 1; j < MARKER_COLOR_TOKENS.length; j += 1) {
        const a = MARKER_COLOR_TOKENS[i];
        const b = MARKER_COLOR_TOKENS[j];
        const d = deltaE(palette[a].base, palette[b].base);
        if (d < MARKER_PALETTE_FLOORS.baseSeparation) {
          failures.push(`${a}/${b} dE=${d.toFixed(1)}`);
        }
      }
    }
    expect(failures).toEqual([]);
  });

  it.each(MODES)('%s: hues within a token are mutually distinguishable', (mode) => {
    const palette = BUILTIN_MARKER_PALETTES[mode];
    const failures: string[] = [];
    for (const token of MARKER_COLOR_TOKENS) {
      const { hues } = palette[token];
      for (let i = 0; i < hues.length; i += 1) {
        for (let j = i + 1; j < hues.length; j += 1) {
          const d = deltaE(hues[i], hues[j]);
          if (d < MARKER_PALETTE_FLOORS.hueSeparation) {
            failures.push(`${token}[${i}/${j}] dE=${d.toFixed(1)}`);
          }
        }
      }
    }
    expect(failures).toEqual([]);
  });

  it.each(MODES)('%s: no hue repeats within a token', (mode) => {
    // Subsumed by the separation floor, but asserted separately because a
    // duplicate is a copy-paste slip with a different fix than a tight pair.
    for (const token of MARKER_COLOR_TOKENS) {
      const { hues } = BUILTIN_MARKER_PALETTES[mode][token];
      expect(new Set(hues).size, token).toBe(hues.length);
    }
  });
});

describe('marker token palette contrast', () => {
  it.each(MODES)('%s: every colour clears non-text contrast on the bar', (mode) => {
    const surface = MARKER_BAR_SURFACES[mode];
    const palette = BUILTIN_MARKER_PALETTES[mode];
    const failures: string[] = [];
    for (const token of MARKER_COLOR_TOKENS) {
      for (const color of [palette[token].base, ...palette[token].hues]) {
        const ratio = contrastRatio(color, surface);
        if (ratio < MARKER_PALETTE_FLOORS.contrast) {
          failures.push(`${token}:${color} ratio=${ratio.toFixed(2)}`);
        }
      }
    }
    expect(failures).toEqual([]);
  });
});

describe('marker token palette modes', () => {
  it('authors light and dark independently', () => {
    // Identical columns would mean one was not authored for its own lightness
    // band — the failure mode a derived flip produces.
    for (const token of MARKER_COLOR_TOKENS) {
      expect(BUILTIN_MARKER_PALETTES.light[token].base).not.toBe(
        BUILTIN_MARKER_PALETTES.dark[token].base
      );
    }
  });

  it('keeps a hue INDEX meaning the same instance in both modes', () => {
    // Ramp lengths must match per token. If light had 4 and dark 6, hue 4 would
    // wrap to a different instance in light than in dark, so a level's colour
    // identity would change on a light/dark switch.
    for (const token of MARKER_COLOR_TOKENS) {
      expect(BUILTIN_MARKER_PALETTES.light[token].hues.length, token).toBe(
        BUILTIN_MARKER_PALETTES.dark[token].hues.length
      );
    }
  });

  it('falls back to a real palette for an unrecognised mode', () => {
    const bogus = 'sepia' as 'light';
    expect(builtinMarkerPalette(bogus)).toBe(BUILTIN_MARKER_PALETTES.dark);
  });
});

describe('resolveMarkerPalette', () => {
  it('returns the built-ins when a theme authors nothing', () => {
    // Every theme persisted before this feature is in this state.
    expect(resolveMarkerPalette(undefined, 'dark')).toBe(BUILTIN_MARKER_PALETTES.dark);
    expect(resolveMarkerPalette({}, 'light')).toBe(BUILTIN_MARKER_PALETTES.light);
  });

  it('fills gaps PER TOKEN, not all-or-nothing', () => {
    // A theme customising `people` must not lose the built-in `compliance` ramp.
    const resolved = resolveMarkerPalette(
      { dark: { people: { base: '#ff00ff', hues: ['#ff00ff', '#00ffff'] } } },
      'dark'
    );
    expect(resolved.people.base).toBe('#ff00ff');
    expect(resolved.people.hues).toEqual(['#ff00ff', '#00ffff']);
    expect(resolved.compliance).toEqual(BUILTIN_MARKER_PALETTES.dark.compliance);
    for (const token of MARKER_COLOR_TOKENS) expect(resolved[token]).toBeDefined();
  });

  it('backfills hues when a theme sets only a base', () => {
    const resolved = resolveMarkerPalette({ dark: { speech: { base: '#123456' } } }, 'dark');
    expect(resolved.speech.base).toBe('#123456');
    expect(resolved.speech.hues).toEqual(BUILTIN_MARKER_PALETTES.dark.speech.hues);
  });

  it('treats an empty hue array as absent', () => {
    // Honouring it literally would make `hues[i]` undefined and paint an
    // invisible marker — a silent failure rather than a visible one.
    const resolved = resolveMarkerPalette({ dark: { audio: { hues: [] } } }, 'dark');
    expect(resolved.audio.hues).toEqual(BUILTIN_MARKER_PALETTES.dark.audio.hues);
  });

  it('applies only the requested mode', () => {
    const override = { light: { neutral: { base: '#abcdef' } } };
    expect(resolveMarkerPalette(override, 'light').neutral.base).toBe('#abcdef');
    expect(resolveMarkerPalette(override, 'dark').neutral.base).toBe(
      BUILTIN_MARKER_PALETTES.dark.neutral.base
    );
  });
});

describe('isMarkerColorToken', () => {
  it('accepts every declared token and nothing else', () => {
    for (const token of MARKER_COLOR_TOKENS) expect(isMarkerColorToken(token)).toBe(true);
    for (const value of ['Speech', 'severity', '', null, undefined, 7, {}]) {
      expect(isMarkerColorToken(value)).toBe(false);
    }
  });
});

describe('markerTokenForNamespace', () => {
  it('gives every namespace a real family from its kind, with no name list', () => {
    for (const ns of ['audio.transcript', 'editorial.stories', 'brand.new.lane', 'x']) {
      const token = markerTokenForNamespace(ns);
      expect(AUTO_MARKER_TOKENS).toContain(token);
    }
    expect(markerTokenForNamespace('editorial.stories.pegasus')).toBe(
      markerTokenForNamespace('editorial.stories')
    );
    expect(laneKind('editorial.stories.pegasus')).toBe('editorial.stories');
  });

  it('only an empty namespace is neutral', () => {
    expect(markerTokenForNamespace('')).toBe('neutral');
  });

  it('hashes exactly like the server', () => {
    // Same vectors as backend tests/assets/test_marker_bars.py.
    expect(fnv1a('editorial.stories')).toBe(0x661711a9);
    expect(fnv1a('audio.transcript')).toBe(0x4a6c605b);
  });

  it('never auto-assigns neutral or the per-entity people ramp', () => {
    expect(AUTO_MARKER_TOKENS).not.toContain('neutral');
    expect(AUTO_MARKER_TOKENS).not.toContain('people');
  });
});

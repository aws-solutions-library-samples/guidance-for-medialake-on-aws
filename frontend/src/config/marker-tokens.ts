/**
 * Semantic marker-colour tokens for timeline marker bars — theme config.
 *
 * Marker colour has TWO dimensions, and keeping them apart is what lets one
 * mechanism cover four requirements:
 *
 * - a **token** says what KIND of lane this is (`speech`, `shots`, `people`…);
 * - the **hues** inside a token say WHICH INSTANCE (a level value, an entity, a
 *   severity within a compliance lane).
 *
 * So lane distinction is "different token", level split is "different hue in the
 * same token", per-entity colour is "hash the entity id into the
 * token's hues", and severity is "hues within `compliance`" — no fourth
 * mechanism, and a `people` bar and a transcript bar agree on a person's colour
 * without coordinating, because both index the same token by the same entity id.
 *
 * WHY TOKENS RATHER THAN PALETTE SLOTS
 * This replaces an 8-slot categorical palette indexed by a family→slot table.
 * "Slot 4" is not a concept a theme author can reason about; "shots" is. Tokens
 * also let the server introduce a kind of lane without a frontend release,
 * which a fixed slot count cannot.
 *
 * WHY A STRING UNION AND NOT A NUMERIC ENUM
 * The token travels on the wire. A numeric enum would pin the vocabulary to a
 * frontend release: a server that started sending a new token would render as a
 * bare number the client could not name. With strings, an unrecognised token
 * degrades to `neutral` and stays debuggable.
 *
 * WHY SEVERITY IS NOT A TOKEN
 * Severity is orthogonal to identity. If it were a token, a compliance lane's
 * colour would change with its worst current finding — the lane would appear to
 * become a different lane. Severity lives in `compliance`'s hues instead.
 *
 * AUTHORING RULES
 * Light and dark are authored INDEPENDENTLY, never a derived flip of one
 * another: a flipped light palette either washes out or fails contrast against
 * the dark chart surface.
 *
 * `hues` is variable-length on purpose. Low-cardinality tokens need a handful;
 * `people` needs enough to carry a documentary's cast, so it spans hue families
 * rather than shades of one colour. Hues WRAP past the end, which is acceptable
 * only because a marker's label is always present — colour is never the sole
 * carrier of identity.
 *
 * What is machine-checked lives in `__tests__/marker-tokens.test.ts`: structural
 * completeness, distinguishable `base` colours, distinguishable hues within a
 * token, and contrast against the chart surface, over the built-ins in both
 * modes. Runtime-authored themes may violate those and are not gated.
 */

import type { ColorMode } from './theme-types';

/**
 * The kinds of lane a marker bar can represent.
 *
 * Additive by design — a new token needs a default entry in
 * {@link BUILTIN_MARKER_PALETTES} and nothing else, and older persisted themes
 * that predate it are filled in by the resolver's per-token defaulting.
 */
export type MarkerColorToken =
  | 'speech'
  | 'shots'
  | 'scenes'
  | 'people'
  | 'objects'
  | 'text'
  | 'audio'
  | 'annotations'
  | 'compliance'
  | 'technical'
  | 'neutral';

/**
 * Every token, in a stable order.
 *
 * Iteration order matters for the authoring UI and for test output only — the
 * tokens carry no ordinal meaning, unlike the palette slots this replaced.
 */
export const MARKER_COLOR_TOKENS = [
  'speech',
  'shots',
  'scenes',
  'people',
  'objects',
  'text',
  'audio',
  'annotations',
  'compliance',
  'technical',
  'neutral',
] as const satisfies readonly MarkerColorToken[];

/** The token an unrecognised or absent value resolves to. */
export const FALLBACK_MARKER_TOKEN: MarkerColorToken = 'neutral';

/** Type guard for a token arriving from the wire or from persisted config. */
export function isMarkerColorToken(value: unknown): value is MarkerColorToken {
  return typeof value === 'string' && (MARKER_COLOR_TOKENS as readonly string[]).includes(value);
}

/** One token's colours: its identity, plus the hues that distinguish instances. */
export interface MarkerTokenColors {
  /** The token's identity colour — the lane dot and label chip. */
  readonly base: string;
  /** Instance colours: level values, entities, severities. Wraps. */
  readonly hues: readonly string[];
}

/** A complete palette: every token resolved. What consumers receive. */
export type MarkerTokenPalette = Record<MarkerColorToken, MarkerTokenColors>;

/**
 * What a THEME may author — partial at both levels.
 *
 * A theme may omit the palette entirely, omit a mode, omit individual tokens,
 * or supply a token's `base` without its `hues`. Every persisted theme today
 * predates this feature and so omits all of it, and every theme persisted
 * before a future token is added will omit that token. Partial-at-every-level
 * is the only shape that does not require a migration per addition.
 */
export interface MarkerPaletteOverride {
  readonly light?: MarkerPaletteModeOverride;
  readonly dark?: MarkerPaletteModeOverride;
}

/** One colour mode's partial authoring. */
export type MarkerPaletteModeOverride = {
  readonly [K in MarkerColorToken]?: Partial<MarkerTokenColors>;
};

// Built-in palettes

/**
 * The dark column.
 *
 * MEASURED, not eyeballed — the numbers below are what
 * `__tests__/marker-tokens.test.ts` asserts, and they were produced by search
 * rather than by hand:
 *
 * - every token `base` is >= 15 CIE76 dE from every other token's base
 *   (worst pair here: technical/neutral at 24.5);
 * - every pair of hues within a token is >= 10 dE (worst: compliance at 10.4);
 * - every colour clears 3:1 WCAG non-text contrast against the marker-bar
 *   surface (worst: 3.01).
 *
 * Ramp LENGTHS differ per token and that is deliberate: a ramp runs as long as
 * the colour space allows at the separation floor, so the low-chroma tokens
 * (`technical`, `neutral`) are shorter than the chromatic ones. `people` is the
 * cast list and spans hue families rather than shades of pink.
 *
 * Lengths MATCH the light column per token, because a hue INDEX has to mean the
 * same instance in both modes — otherwise a level would change identity on a
 * light/dark switch.
 */
const DARK: MarkerTokenPalette = {
  speech: {
    base: '#14a8fd',
    hues: ['#14a8fd', '#a7d0fd', '#2e7fba', '#d3e4fa'],
  },
  shots: {
    base: '#fc8d63',
    hues: ['#fc8d63', '#fdcdbb', '#d75f32', '#a25638', '#fcb397', '#f36833'],
  },
  scenes: {
    base: '#f5b63c',
    hues: ['#f5b63c', '#fee1ba', '#c58f19', '#9c6f00', '#fed494'],
  },
  people: {
    base: '#ed7bae',
    hues: [
      '#ed7bae',
      '#46f6da',
      '#796e0b',
      '#19a9f9',
      '#ffd5b2',
      '#277877',
      '#c66646',
      '#bdeb8f',
      '#7b5db0',
      '#afe5fa',
      '#309353',
      '#fbd0f5',
    ],
  },
  objects: {
    base: '#63c486',
    hues: ['#63c486', '#9eeeb7', '#319b5e', '#d2fede', '#2e7e4e'],
  },
  text: {
    base: '#23c2d0',
    hues: ['#23c2d0', '#80edf8', '#1397a2', '#d8fafd', '#1f7b83'],
  },
  audio: {
    base: '#bd94eb',
    hues: ['#bd94eb', '#e2c7fd', '#946cc4', '#f1e3fe', '#7f5fa4', '#7a6394'],
  },
  annotations: {
    base: '#93b758',
    hues: ['#93b758', '#c4e28f', '#698f2c', '#eafec2', '#567428', '#b8cb96'],
  },
  compliance: {
    base: '#f96f77',
    hues: ['#f96f77', '#feb3b3', '#cf4151', '#f9d4d3', '#ae4b51', '#ec455a'],
  },
  technical: {
    base: '#7f99ad',
    hues: ['#7f99ad', '#adc4d5', '#577386', '#daeaf7'],
  },
  neutral: {
    base: '#c3c1b8',
    hues: ['#c3c1b8', '#f0eee6', '#9b998f'],
  },
};

/**
 * The light column, authored for the light lightness band.
 *
 * Not a transformation of {@link DARK}: each entry was solved independently
 * against the LIGHT marker-bar surface, because a flipped dark palette either
 * washes out or drops below the contrast floor. Hue identity is preserved
 * across the two columns (a `speech` lane is blue in both), and ramp lengths
 * match per token so a hue index means the same instance in either mode.
 *
 * Same measured floors as {@link DARK}; worst cases here are base dE 20.1
 * (text/technical), hue dE 10.4 (compliance) and contrast 3.01.
 */
const LIGHT: MarkerTokenPalette = {
  speech: {
    base: '#0d689e',
    hues: ['#0d689e', '#2b92d8', '#034369', '#568bbc'],
  },
  shots: {
    base: '#cb5a2f',
    hues: ['#cb5a2f', '#cd6b45', '#9f3004', '#bf775b', '#6b1f01', '#ba3701'],
  },
  scenes: {
    base: '#af7d09',
    hues: ['#af7d09', '#916814', '#6b4a00', '#a17e43', '#523905'],
  },
  people: {
    base: '#be5084',
    hues: [
      '#be5084',
      '#199963',
      '#0b8fc9',
      '#7d5000',
      '#403c8b',
      '#0e4f4e',
      '#871f23',
      '#344e00',
      '#8a8b2c',
      '#a472c5',
      '#cc6b4b',
      '#22949f',
    ],
  },
  objects: {
    base: '#288d54',
    hues: ['#288d54', '#0e6437', '#609470', '#004321', '#042f17'],
  },
  text: {
    base: '#1d7e86',
    hues: ['#1d7e86', '#159aa5', '#14565c', '#00363b', '#549399'],
  },
  audio: {
    base: '#815cae',
    hues: ['#815cae', '#9978bf', '#5a3789', '#957cae', '#381e5c', '#44305c'],
  },
  annotations: {
    base: '#5e8225',
    hues: ['#5e8225', '#759245', '#3a5c00', '#778b55', '#253b00', '#1b2800'],
  },
  compliance: {
    base: '#c84250',
    hues: ['#c84250', '#db676e', '#9e052d', '#c67476', '#66031a', '#ba0036'],
  },
  technical: {
    base: '#4c6678',
    hues: ['#4c6678', '#788e9f', '#274355', '#0f2633'],
  },
  neutral: {
    base: '#8d8b84',
    hues: ['#8d8b84', '#68665d', '#484740'],
  },
};

/** The built-in default palette per colour mode. */
export const BUILTIN_MARKER_PALETTES: Record<ColorMode, MarkerTokenPalette> = {
  light: LIGHT,
  dark: DARK,
};

/**
 * The surface each mode's palette was solved for contrast against — the marker
 * BAR's own track background, not the page surface.
 *
 * Exported so the palette invariant test asserts against the same reference the
 * palette was generated from. A duplicated literal in the test would let the two
 * drift, and the test would then be checking a contrast ratio nobody designed
 * for.
 *
 * Approximate by nature: the bar background comes from the Omakase chroming, so
 * these are the representative values, not a value read back from the canvas.
 * They are the conservative end of each mode's range.
 */
export const MARKER_BAR_SURFACES: Record<ColorMode, string> = {
  light: '#eef2f7',
  dark: '#1a2130',
};

/**
 * Separation and contrast floors the BUILT-IN palettes are held to.
 *
 * Built-ins only. Runtime-authored themes (custom/admin) may violate these by
 * decision — a poor tenant palette is an aesthetic problem, not a data-integrity
 * one, and gating it at write time would stop a tenant authoring the palette
 * they want.
 */
export const MARKER_PALETTE_FLOORS = {
  /** CIE76 dE between any two tokens' `base` colours. */
  baseSeparation: 15,
  /** CIE76 dE between any two hues within one token. */
  hueSeparation: 10,
  /** WCAG non-text contrast (1.4.11) against {@link MARKER_BAR_SURFACES}. */
  contrast: 3,
} as const;

/**
 * The built-in palette for a mode, defaulting to dark for an unrecognised
 * value (a persisted mode string must not be able to blank every marker).
 */
export function builtinMarkerPalette(mode: ColorMode): MarkerTokenPalette {
  return BUILTIN_MARKER_PALETTES[mode] ?? BUILTIN_MARKER_PALETTES.dark;
}

// Namespace → token fallback

/**
 * The families a lane is painted from automatically, in the SAME fixed order the
 * server uses (`AUTO_MARKER_TOKENS` in backend `domain/marker_bars.py`).
 *
 * `neutral` is left out (it is how an unknown token renders on an older client) and
 * so is `people` (the per-entity ramp, whose hues span families).
 */
export const AUTO_MARKER_TOKENS = [
  'speech',
  'shots',
  'scenes',
  'objects',
  'text',
  'audio',
  'annotations',
  'compliance',
  'technical',
] as const satisfies readonly MarkerColorToken[];

/** A lane's kind: its first two dotted segments. Producer lanes share their kind's. */
export function laneKind(namespace: string): string {
  return namespace.split('.').filter(Boolean).slice(0, 2).join('.');
}

/** 32-bit FNV-1a over UTF-8 — identical to the server's `_fnv1a`. */
export function fnv1a(text: string): number {
  let value = 0x811c9dc5;
  for (const byte of new TextEncoder().encode(text)) {
    value = Math.imul(value ^ byte, 0x01000193) >>> 0;
  }
  return value >>> 0;
}

/**
 * The family a namespace PREFERS, from its kind alone — no name list, so every lane
 * gets a colour, including one no one has seen before.
 *
 * The server is the authority: it also keeps two kinds on one asset from sharing a
 * family (which a hash alone cannot) and sends the answer on every bar. This mirror
 * is the fallback for a lane that arrives without a token.
 */
export function markerTokenForNamespace(namespace: string): MarkerColorToken {
  const kind = laneKind(namespace);
  if (!kind) return FALLBACK_MARKER_TOKEN;
  return AUTO_MARKER_TOKENS[fnv1a(kind) % AUTO_MARKER_TOKENS.length];
}

/**
 * Resolve a theme's partial authoring into a COMPLETE palette.
 *
 * Defaulting happens at three levels, because all three gaps really occur:
 *
 * 1. no palette at all — every theme persisted before this feature;
 * 2. a missing token — every theme persisted before a token is added later;
 * 3. a token with `base` but no `hues` (or an EMPTY `hues`) — the authoring UI
 *    lets someone set an identity colour without filling a ramp, and an empty
 *    ramp would make `hues[i]` undefined and paint `undefined` into a canvas
 *    fill.
 *
 * Per-token rather than all-or-nothing on purpose: a theme that customises
 * `people` should not lose the built-in `compliance` ramp.
 */
export function resolveMarkerPalette(
  override: MarkerPaletteOverride | undefined,
  mode: ColorMode
): MarkerTokenPalette {
  const base = builtinMarkerPalette(mode);
  const authored = mode === 'light' ? override?.light : override?.dark;
  if (!authored) return base;

  const resolved = {} as Record<MarkerColorToken, MarkerTokenColors>;
  for (const token of MARKER_COLOR_TOKENS) {
    const fallback = base[token];
    const custom = authored[token];
    if (!custom) {
      resolved[token] = fallback;
      continue;
    }
    // An empty `hues` array is treated as absent, not as "no hues": indexing it
    // yields undefined, and a canvas fill of `undefined` is an invisible marker.
    const hues = custom.hues?.length ? custom.hues : fallback.hues;
    resolved[token] = { base: custom.base ?? fallback.base, hues };
  }
  return resolved;
}

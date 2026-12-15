/**
 * Contrast audit — WCAG AA guarantees for interactive color roles.
 *
 * Validates, for every built-in theme × color mode:
 * 1. Text on primary fills (buttons, selected toggles) meets AA (≥ 4.5:1)
 * 2. Primary used AS text (links, selected labels, tonal buttons) meets AA
 *    against the theme background
 * 3. Text on danger fills meets AA
 * 4. Hover/active fills are solid derived colors distinct from the base fill
 * 5. Focus rings meet WCAG 2.2 non-text contrast (≥ 3:1) against the theme
 *    background, accounting for the ring's alpha compositing
 * 6. Placeholder/secondary text meets AA against the theme background
 *
 * These properties hold by construction (onColor / ensureTextContrast /
 * deriveFocusRing are luminance-driven), so this suite guards against future
 * palette edits that would silently break button/selection readability.
 *
 * The entity-view delta extends the matrix at the bottom of this
 * file: the emitted `--identity-*-ink` vars over the resolved surface tier, the
 * ten `--ev-*` feature tokens against the surface each one actually sits on, and
 * the micro type scale's mandated pairings.
 *
 * Two properties of the delta rows are deliberate and load-bearing:
 *
 * 1. They assert the **emitted CSS variables** from `resolveToCSS`, not the
 *    return values of the helpers that compute them. A helper with no consumer
 *    is a false green — it can pass while the shipped Tailwind utility resolves
 *    a different, failing value.
 * 2. They run both `reduceEffects` settings. `reduceEffects: true` resolves the
 *    opaque SOLID surface tier for all 12 glass-first themes, and it is the ONLY
 *    tier `classic` and `brutalist` ever render, so a glass-only matrix measures
 *    a surface those users never see.
 */

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect } from 'vitest';
import {
  EV_CATEGORY_COUNT,
  deriveTokens,
  deriveFieldPanelTokens,
  FIELD_BOX_EDGE_MIN,
  FIELD_OUTLINE_MIN,
  onColor,
  ensureTextContrast,
  contrastRatio,
  resolveTheme,
  resolveToCSS,
} from '../theme-resolver';
import { COLOR_SCHEMA_PRESETS } from '../theme-presets';
import { themes, type ThemeName, type ThemeMode } from '../themes';
import { builtInThemes } from '@/stores/themeStore';
import type { BuiltInThemeId, ColorMode } from '../theme-types';
import { BUILT_IN_THEME_IDS } from '../theme-types';
import {
  ASSET_KIND_HUE,
  ASSET_KIND_HUE_VAR,
  ASSET_KIND_INK_VAR,
  IDENTITY_NODE_FILL_FOCUS_ALPHA,
  IDENTITY_NODE_FILL_NEIGHBOR_ALPHA,
  IDENTITY_SEED_HUES,
  identityHueFor,
  identityHueVar,
  identityInkVar,
  identityTint,
  identityTintOrFallback,
  isSeededIdentitySlug,
  type SeededIdentitySlug,
} from '../identity-hues';
import tailwindConfig from '../../../tailwind.config';

const AA_TEXT = 4.5;
const NON_TEXT_MIN = 3;
const themeNames = Object.keys(themes) as ThemeName[];
const modes: ThemeMode[] = ['light', 'dark'];

/** Parse '#rrggbb' to [r, g, b]. */
function hexChannels(hex: string): [number, number, number] {
  const h = hex.replace('#', '');
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

/**
 * Effective on-screen color of a (possibly translucent) ring/text color
 * composited over an opaque hex background. Accepts '#rrggbb' or
 * 'rgba(r, g, b, a)'.
 */
function compositeOver(color: string, backgroundHex: string): string {
  const rgbaMatch = color.match(/^rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)$/);
  if (!rgbaMatch) return color; // already opaque hex
  const [, r, g, b, a] = rgbaMatch;
  const alpha = parseFloat(a);
  const [br, bg, bb] = hexChannels(backgroundHex);
  const ch = (fg: string, bgc: number) => Math.round(parseInt(fg, 10) * alpha + bgc * (1 - alpha));
  const toHex = (v: number) => Math.max(0, Math.min(255, v)).toString(16).padStart(2, '0');
  return `#${toHex(ch(r, br))}${toHex(ch(g, bg))}${toHex(ch(b, bb))}`;
}

/** Every (theme, mode) pair the matrix runs — 14 built-in themes × 2 modes. */
const themeModes: ReadonlyArray<[ThemeName, ThemeMode]> = themeNames.flatMap((t) =>
  modes.map((m): [ThemeName, ThemeMode] => [t, m])
);

/**
 * `reduceEffects` is a shipped accessibility/performance setting, not a dev
 * toggle: with it on, all 12 glass-first themes resolve their OPAQUE SOLID
 * surface tier. Every entity-view row therefore runs both settings — 14 themes
 * × 2 color modes × 2 settings = 56 combinations.
 *
 * Sampling only the glass tier hid two things. The solid tier is what actually
 * renders for every reduce-effects session, and it is also the ONLY tier
 * `classic` and `brutalist` ever render (`surfaceStyle: 'solid'`), so the glass
 * config the matrix used to read for those two themes is a value the user never
 * sees.
 */
const themeModeEffects: ReadonlyArray<[ThemeName, ThemeMode, boolean]> = themeNames.flatMap((t) =>
  modes.flatMap((m) =>
    [false, true].map((reduce): [ThemeName, ThemeMode, boolean] => [t, m, reduce])
  )
);

/**
 * The opaque surfaces the entity-view tokens are measured against, per
 * theme × mode × reduceEffects.
 *
 * `surface` is read from `resolveToCSS`'s `--surface-bg` rather than from the
 * raw `themes[t].glass[mode]` config, so it follows `effectiveSurfaceTier` —
 * translucent glass for glass themes at full effects, an opaque hex for solid
 * themes and for any reduce-effects session. It is then composited over the page
 * background, because what the user sees through the glass is the only thing a
 * contrast ratio can be about. `deriveIdentityInkTokens` and
 * `deriveFeatureTokens` derive against exactly this value, so derivation and
 * assertion agree on which tier is under test.
 */
function surfaceTiers(themeName: ThemeName, mode: ThemeMode, reduceEffects = false) {
  const colors = themes[themeName].colors[mode];
  const css = resolveToCSS(
    resolveTheme(
      { tier: 'builtin', theme: builtInThemes[themeName as BuiltInThemeId] },
      mode as ColorMode,
      reduceEffects
    )
  );
  return {
    colors,
    css,
    /** `card` tier — `mcard`, entity cards, chips, strips. */
    glass: compositeOver(css['--surface-bg'], colors.background),
    /** `modal` tier — the Graph Modal shell the graph labels sit on. */
    elevated: compositeOver(css['--surface-elevated-bg'], colors.background),
  };
}

const INDEX_CSS = readFileSync(
  resolve(dirname(fileURLToPath(import.meta.url)), '../../index.css'),
  'utf8'
);

/** The body of a top-level rule block in index.css (no nested braces there). */
function cssRuleBlock(selector: string): string {
  const start = INDEX_CSS.indexOf(`${selector} {`);
  expect(start, `${selector} block present in index.css`).toBeGreaterThan(-1);
  return INDEX_CSS.slice(start, INDEX_CSS.indexOf('\n}', start));
}

describe('Contrast audit: primary/danger fills and primary-as-text', () => {
  describe.each(themeNames)('theme: %s', (themeName) => {
    describe.each(modes)('mode: %s', (mode) => {
      const colors = themes[themeName].colors[mode];
      const derived = deriveTokens(colors, mode);

      it('text on primary fill meets WCAG AA (4.5:1)', () => {
        const ink = onColor(colors.primary);
        expect(contrastRatio(ink, colors.primary)).toBeGreaterThanOrEqual(AA_TEXT);
      });

      it('primary-as-text meets WCAG AA against the theme background', () => {
        expect(contrastRatio(derived.primaryText, colors.background)).toBeGreaterThanOrEqual(
          AA_TEXT
        );
      });

      it('hover and active fills are solid colors distinct from the base fill', () => {
        expect(derived.primaryHover).toMatch(/^#[0-9a-f]{6}$/i);
        expect(derived.primaryActive).toMatch(/^#[0-9a-f]{6}$/i);
        expect(derived.primaryHover).not.toBe(colors.primary);
        expect(derived.primaryActive).not.toBe(colors.primary);
        expect(derived.primaryActive).not.toBe(derived.primaryHover);
      });

      it('tonal (subtle) tokens are translucent primary tints', () => {
        expect(derived.primarySubtle).toMatch(/^rgba\(/);
        expect(derived.primarySubtleHover).toMatch(/^rgba\(/);
      });
    });
  });

  describe('status fills', () => {
    it.each(BUILT_IN_THEME_IDS)(
      '%s: text on danger fill meets WCAG AA in both modes',
      (id: BuiltInThemeId) => {
        for (const mode of ['light', 'dark'] as ColorMode[]) {
          const resolved = resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, mode, false);
          const ink = onColor(resolved.status.danger);
          expect(contrastRatio(ink, resolved.status.danger)).toBeGreaterThanOrEqual(AA_TEXT);
        }
      }
    );
  });

  describe('resolveToCSS exposes the derived interaction tokens', () => {
    it.each(BUILT_IN_THEME_IDS)('%s: all interaction CSS vars present', (id: BuiltInThemeId) => {
      for (const mode of ['light', 'dark'] as ColorMode[]) {
        const resolved = resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, mode, false);
        const css = resolveToCSS(resolved);

        for (const key of [
          '--color-primary-hover',
          '--color-primary-active',
          '--color-primary-subtle',
          '--color-primary-subtle-hover',
          '--color-primary-text',
          '--color-text-on-primary',
          '--color-secondary-text',
          '--color-danger-hover',
          '--color-text-on-danger',
        ]) {
          expect(css[key], `${id}/${mode}: ${key}`).toBeTruthy();
        }

        // on-primary must be readable on the primary fill
        expect(
          contrastRatio(css['--color-text-on-primary'], css['--color-primary'])
        ).toBeGreaterThanOrEqual(AA_TEXT);
      }
    });
  });

  describe('focus ring visibility (WCAG 2.2 non-text contrast)', () => {
    describe.each(themeNames)('theme: %s', (themeName) => {
      it.each(modes)(
        '%s: derived focus ring composites to ≥ 3:1 against the theme background',
        (mode) => {
          const colors = themes[themeName].colors[mode];
          const derived = deriveTokens(colors, mode);
          const effective = compositeOver(derived.focusRing, colors.background);
          expect(
            contrastRatio(effective, colors.background),
            `${themeName}/${mode}: focus ring ${derived.focusRing} over ${colors.background}`
          ).toBeGreaterThanOrEqual(NON_TEXT_MIN);
        }
      );

      it.each(modes)(
        '%s: --color-focus-ring (component focus-visible ring) meets 3:1 against background and surface',
        (mode) => {
          const colors = themes[themeName].colors[mode];
          const resolved = resolveTheme(
            { tier: 'builtin', theme: builtInThemes[themeName as BuiltInThemeId] },
            mode as ColorMode,
            false
          );
          const css = resolveToCSS(resolved);
          const ring = css['--color-focus-ring'];
          expect(ring, `${themeName}/${mode}: --color-focus-ring emitted`).toBeTruthy();
          for (const surface of [colors.background, colors.surface]) {
            expect(
              contrastRatio(ring, surface),
              `${themeName}/${mode}: focus ring ${ring} vs ${surface}`
            ).toBeGreaterThanOrEqual(NON_TEXT_MIN);
          }
        }
      );
    });
  });

  describe('placeholder / secondary text', () => {
    describe.each(themeNames)('theme: %s', (themeName) => {
      it.each(modes)(
        '%s: textSecondary (placeholder color) meets AA against background and surface',
        (mode) => {
          const colors = themes[themeName].colors[mode];
          for (const surface of [colors.background, colors.surface]) {
            expect(
              contrastRatio(colors.textSecondary, surface),
              `${themeName}/${mode}: textSecondary ${colors.textSecondary} vs ${surface}`
            ).toBeGreaterThanOrEqual(AA_TEXT);
          }
        }
      );
    });
  });

  describe('ensureTextContrast', () => {
    it('is a no-op for already-compliant pairs', () => {
      expect(ensureTextContrast('#1d4ed8', '#ffffff')).toBe('#1d4ed8');
    });

    it('adjusts non-compliant colors to reach AA', () => {
      const adjusted = ensureTextContrast('#a5b4fc', '#ffffff');
      expect(contrastRatio(adjusted, '#ffffff')).toBeGreaterThanOrEqual(AA_TEXT);
    });

    it('lightens instead of darkens on dark backgrounds', () => {
      const adjusted = ensureTextContrast('#1e40af', '#0f172a');
      expect(contrastRatio(adjusted, '#0f172a')).toBeGreaterThanOrEqual(AA_TEXT);
    });
  });
});

// Entity View Builder delta tokens
//
// The build gate for the feature's delta design tokens. Every row runs all 14
// built-in themes × both color modes; a row that fails is fixed in the
// derivation, never by relaxing the threshold or excusing a theme.

const IDENTITY_SLUGS = Object.keys(IDENTITY_SEED_HUES) as SeededIdentitySlug[];

const NODE_FILL_ALPHAS = [IDENTITY_NODE_FILL_FOCUS_ALPHA, IDENTITY_NODE_FILL_NEIGHBOR_ALPHA];

/**
 * Everything the graph paints an identity color for: the eight seeded entity
 * types plus the asset KIND. Each row pairs the mode-invariant RAW seed with the
 * theme-derived INK var that `text-identity-*` / `ring-identity-*` resolve.
 *
 * `asset` is deliberately NOT reachable through `identityHueFor` — it is a kind,
 * never an entity type — so its raw hue comes from the constant.
 */
const IDENTITY_INK_ROWS: ReadonlyArray<{
  readonly slug: string;
  readonly raw: string;
  readonly inkVar: string;
}> = [
  ...IDENTITY_SLUGS.map((slug) => ({
    slug,
    raw: IDENTITY_SEED_HUES[slug],
    inkVar: identityInkVar(slug),
  })),
  { slug: 'asset', raw: ASSET_KIND_HUE, inkVar: ASSET_KIND_INK_VAR },
];

describe('Entity-view identity ink over the resolved surface tier', () => {
  /**
   * The row that matters: it measures the SHIPPED token — the
   * `--identity-{slug}-ink` var `resolveToCSS` emits and `text-identity-*` /
   * `ring-identity-*` resolve — not a helper's return value. Asserting the
   * helper would be a false green, because a helper with no consumer proves
   * nothing about what the commit paints.
   */
  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): every emitted --identity-*-ink clears 3:1 non-text against the resolved surface tier',
    (themeName, mode, reduceEffects) => {
      const { css, glass } = surfaceTiers(themeName, mode, reduceEffects);
      for (const { raw, inkVar } of IDENTITY_INK_ROWS) {
        const ink = css[inkVar];
        expect(ink, `${themeName}/${mode}: ${inkVar} emitted`).toBeTruthy();
        expect(
          contrastRatio(ink, glass),
          `${themeName}/${mode}/reduce=${reduceEffects}: ${inkVar} ${ink} (raw ${raw}) over surface ${glass}`
        ).toBeGreaterThanOrEqual(NON_TEXT_MIN);
      }
    }
  );

  /**
   * THE gate for the shipped identity chip — **unconditional, no fallback escape.**
   *
   * `identitySurface` (`features/entities/view-renderer/identity/identityClasses.ts`)
   * paints `bg-identity-{slot}-raw/28` for every seeded slot with NO contrast
   * condition, and `EntityTypeChip` deliberately never calls
   * `identityTintOrFallback` — it has no resolved opaque text/backdrop to pass.
   * **No production caller implements the fallback.**
   *
   * So this row measures `identityTint` directly. A row that skipped on
   * `identityTintOrFallback(...) === null` would prove only the DISJUNCTION "AA **or**
   * the fallback dropped the tint", which is equivalent to "the chip is AA" only for
   * a caller that actually implements the fallback. Measured: lightening theme text
   * 12% put 6 of 8 hues below AA on catppuccin/light with the disjunctive row still
   * green, because two survivors were enough to satisfy the "not ALL fall back" row
   * below. That is the hole this row closes.
   *
   * If this ever fails the fix is to restore the margin in the palette, or to give
   * the chip a real resolved-colour fallback — never to reintroduce a `continue`.
   */
  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): text-text on every seeded identity tint clears AA with no fallback escape',
    (themeName, mode, reduceEffects) => {
      const { colors, glass } = surfaceTiers(themeName, mode, reduceEffects);
      for (const slug of IDENTITY_SLUGS) {
        for (const alpha of NODE_FILL_ALPHAS) {
          expect(
            contrastRatio(colors.text, compositeOver(identityTint(slug, alpha), glass)),
            `${themeName}/${mode}/reduce=${reduceEffects}: text ${colors.text} on ${slug} tint @${alpha} over surface ${glass} — the chip paints this unconditionally`
          ).toBeGreaterThanOrEqual(AA_TEXT);
        }
      }
    }
  );

  /**
   * The matrix-wide worst margin, as one number, so a palette edit that erodes the
   * headroom without crossing the floor is still visible in a diff.
   *
   * Measured at the time of writing: **4.700** (nord / dark / reduceEffects=true,
   * person teal at α=.28) — 0.200 above the 4.5 floor, and zero hues engaging the
   * fallback anywhere in the 56-combination matrix.
   */
  it('reports the worst AA margin across the whole identity tint matrix', () => {
    let worst = Number.POSITIVE_INFINITY;
    let where = '';
    for (const [themeName, mode, reduceEffects] of themeModeEffects) {
      const { colors, glass } = surfaceTiers(themeName, mode, reduceEffects);
      for (const slug of IDENTITY_SLUGS) {
        for (const alpha of NODE_FILL_ALPHAS) {
          const ratio = contrastRatio(colors.text, compositeOver(identityTint(slug, alpha), glass));
          if (ratio < worst) {
            worst = ratio;
            where = `${themeName}/${mode}/reduce=${reduceEffects}/${slug}@${alpha}`;
          }
        }
      }
    }
    expect(
      worst,
      `worst identity-tint AA margin: ${worst.toFixed(3)} at ${where}`
    ).toBeGreaterThanOrEqual(AA_TEXT);
  });

  /**
   * The DISJUNCTIVE row, kept for a FUTURE caller that implements the fallback.
   *
   * `identityTintOrFallback` has no call site today. When one arrives — a caller that
   * can read the resolved opaque text and backdrop and act on a `null` — this is the
   * property it needs: whatever the helper returns is either AA or nothing. It is
   * deliberately NOT the gate for `EntityTypeChip`; that is the unconditional row
   * above.
   */
  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): identityTintOrFallback returns AA-or-null, for a future caller that implements the fallback',
    (themeName, mode, reduceEffects) => {
      const { colors, glass } = surfaceTiers(themeName, mode, reduceEffects);
      for (const slug of IDENTITY_SLUGS) {
        for (const alpha of NODE_FILL_ALPHAS) {
          const tint = identityTintOrFallback(slug, alpha, colors.text, glass);
          if (tint === null) continue; // fallback engaged: tint dropped, icon + label retained
          expect(
            contrastRatio(colors.text, compositeOver(tint, glass)),
            `${themeName}/${mode}/reduce=${reduceEffects}: text ${colors.text} on ${slug} tint @${alpha} over surface ${glass}`
          ).toBeGreaterThanOrEqual(AA_TEXT);
        }
      }
    }
  );

  /**
   * A weak companion to the disjunctive row above, kept only to catch a
   * fully-neutral matrix. It is NOT a gate: it needs all eight hues to drop before
   * it trips, so it stayed green while 6 of 8 fell back. The unconditional row is
   * what protects the chip.
   */
  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): the seeded eight do not ALL fall back (a fully-neutral matrix is a silent failure)',
    (themeName, mode, reduceEffects) => {
      const { colors, glass } = surfaceTiers(themeName, mode, reduceEffects);
      const surviving = IDENTITY_SLUGS.filter(
        (slug) =>
          identityTintOrFallback(slug, IDENTITY_NODE_FILL_NEIGHBOR_ALPHA, colors.text, glass) !==
          null
      );
      expect(
        surviving.length,
        `${themeName}/${mode}/reduce=${reduceEffects}: every seeded identity tint fell back to neutral — the feature has no per-type identity here`
      ).toBeGreaterThan(0);
    }
  );

  /**
   * The fallback branch has no shipped theme that reaches it (worst real margin
   * 4.99:1 on glass, 4.70:1 on solid — both nord dark, person at .28), so it is
   * dead in the matrix above. Drive it directly, or a `return null` that never
   * happens is indistinguishable from a `return null` that cannot happen.
   */
  it('identityTintOrFallback returns null when the tint would put text below 4.5:1', () => {
    // Mid-grey text on a mid-grey backdrop: no tint can rescue this pairing.
    expect(identityTintOrFallback('person', 0.9, '#7a7a7a', '#808080')).toBeNull();
    // Same inputs, a passing pairing — the guard is the contrast, not the alpha.
    expect(identityTintOrFallback('person', 0.9, '#000000', '#ffffff')).not.toBeNull();
  });

  it('a tint is exactly the slug raw hue at the pinned alpha', () => {
    for (const slug of IDENTITY_SLUGS) {
      const [r, g, b] = [1, 3, 5].map((i) => parseInt(identityHueFor(slug).slice(i, i + 2), 16));
      for (const alpha of NODE_FILL_ALPHAS) {
        expect(identityTint(slug, alpha)).toBe(`rgba(${r}, ${g}, ${b}, ${alpha})`);
      }
    }
  });
});

describe('Entity-view identity hues are mode-invariant by construction', () => {
  const rootBlock = cssRuleBlock(':root');
  const rootLightBlock = cssRuleBlock(':root.light');

  it.each([...IDENTITY_SLUGS.map((s) => identityHueVar(s)), ASSET_KIND_HUE_VAR])(
    '%s is declared in :root and NOT re-declared for light mode',
    (cssVar) => {
      expect(rootBlock, `${cssVar} declared in :root`).toContain(`${cssVar}:`);
      expect(rootLightBlock, `${cssVar} must not be re-declared in :root.light`).not.toContain(
        `${cssVar}:`
      );
    }
  );

  it('index.css identity values match the identity-hues.ts seed table', () => {
    for (const slug of IDENTITY_SLUGS) {
      const declared = new RegExp(`${identityHueVar(slug)}:\\s*([^;]+);`).exec(rootBlock)?.[1];
      expect(declared, `${identityHueVar(slug)} value`).toBe(IDENTITY_SEED_HUES[slug]);
    }
    const asset = new RegExp(`${ASSET_KIND_HUE_VAR}:\\s*([^;]+);`).exec(rootBlock)?.[1];
    expect(asset, 'asset kind hue value').toBe(ASSET_KIND_HUE);
  });

  it('the RAW identity hues are not routed through the theme token registry', () => {
    // The structural half of mode-invariance: a token the theme system owns is
    // resolved per color mode by definition, so an --identity-{slug} entry in
    // the registry would make mode-invariance a convention rather than a fact.
    // The derived `-ink` counterparts are the opposite case and MUST be there.
    const resolved = resolveTheme({ tier: 'builtin', theme: builtInThemes.aurora }, 'dark', false);
    const emitted = Object.keys(resolveToCSS(resolved)).filter((k) => k.startsWith('--identity-'));
    expect(emitted.filter((k) => !k.endsWith('-ink'))).toEqual([]);
    expect(emitted.sort()).toEqual(IDENTITY_INK_ROWS.map((r) => r.inkVar).sort());
  });

  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): the raw hue never varies while its ink follows the surface',
    (themeName, mode, reduceEffects) => {
      const { css } = surfaceTiers(themeName, mode, reduceEffects);
      for (const { slug, raw, inkVar } of IDENTITY_INK_ROWS) {
        // The raw hue never varies by theme, mode or effects setting…
        if (slug !== 'asset') expect(identityHueFor(slug)).toBe(raw);
        // …while the ink is a plain opaque hex resolved for this combination.
        expect(css[inkVar], `${themeName}/${mode}: ${inkVar}`).toMatch(/^#[0-9a-f]{6}$/i);
      }
    }
  );

  it('a slug resolves to one hue regardless of casing or surrounding whitespace', () => {
    for (const slug of IDENTITY_SLUGS) {
      expect(identityHueFor(slug.toUpperCase())).toBe(IDENTITY_SEED_HUES[slug]);
      expect(identityHueFor(` ${slug} `)).toBe(IDENTITY_SEED_HUES[slug]);
    }
  });

  it('organization aliases to the person teal rather than taking a ninth slot', () => {
    expect(identityHueFor('organization')).toBe(IDENTITY_SEED_HUES.person);
    expect(identityHueFor(' Organization ')).toBe(IDENTITY_SEED_HUES.person);
    // An alias is still platform-seeded, not hashed.
    expect(isSeededIdentitySlug('organization')).toBe(true);
  });

  it('isSeededIdentitySlug separates platform seeds from tenant-authored slugs', () => {
    for (const slug of [...IDENTITY_SLUGS, 'organization', 'EPISODE', ' person ']) {
      expect(isSeededIdentitySlug(slug), `${slug} is seeded`).toBe(true);
    }
    for (const slug of ['acme-widget', 'campaign', 'ζώνη', '', 'asset']) {
      expect(isSeededIdentitySlug(slug), `${slug} is not seeded`).toBe(false);
    }
  });

  it('an unknown tenant slug wraps deterministically into a seeded slot, never a throw', () => {
    for (const slug of ['acme-widget', 'campaign', 'ζώνη', '']) {
      const hue = identityHueFor(slug);
      expect(Object.values(IDENTITY_SEED_HUES) as string[]).toContain(hue);
      // Deterministic across calls and insensitive to the same normalisation
      // the seeded path uses, so a tenant type does not change colour on a
      // whitespace edit.
      expect(identityHueFor(slug)).toBe(hue);
      expect(identityHueFor(` ${slug.toUpperCase()} `)).toBe(hue);
      // Wrapping means it can never escape the validated palette.
      expect(hue).not.toBe(ASSET_KIND_HUE);
    }
  });
});

/**
 * The `--ev-*` obligation matrix — one declared artifact rather than nine
 * near-identical tests. `against` names the surface the token sits on;
 * `bgToken` is the token's own tint, composited under it first (the two chips
 * are text on their own wash over glass over the background — two passes).
 */
type FeatureBackdrop = 'background' | 'surface' | 'elevated' | 'glass' | 'markerGround';

interface FeatureTokenRow {
  readonly name: string;
  readonly token: string;
  readonly bgToken?: string;
  readonly against: FeatureBackdrop;
  readonly min: number;
  readonly why: string;
}

const FEATURE_TOKEN_ROWS: readonly FeatureTokenRow[] = [
  {
    name: 'selection ring vs the page background',
    token: '--ev-selection',
    against: 'background',
    min: NON_TEXT_MIN,
    why: 'non-text: builder selection ring / timeline marker ring over the canvas',
  },
  {
    name: 'selection ring vs the card surface',
    token: '--ev-selection',
    against: 'surface',
    min: NON_TEXT_MIN,
    why: 'non-text: the same ring also outlines sections inside the page frame',
  },
  {
    name: 'graph node label vs the Graph Modal surface',
    token: '--ev-graph-node-label',
    against: 'elevated',
    min: AA_TEXT,
    why: 'text on the modal/elevated tier',
  },
  {
    name: 'graph edge label vs the Graph Modal surface',
    token: '--ev-graph-edge-label',
    against: 'elevated',
    min: AA_TEXT,
    why: 'text (mono micro-3) on the modal/elevated tier',
  },
  // There is deliberately NO `marker-ground vs background` row. A ground fill
  // carries no self-contrast obligation: things sit ON it, and the boundary the
  // user sees is the pin ring against the ground. The spine's own reference
  // render settles it — its dark ground (#0f1524) is ~1.1:1 on the page
  // (#0b0b0d), so a 3:1 obligation would fail the reference itself. The whole
  // obligation lives on the next row.
  {
    name: 'map pin ring vs the timeline marker ground',
    token: '--ev-pin-ring',
    against: 'markerGround',
    min: NON_TEXT_MIN,
    why: 'non-text ring sitting ON marker-ground — the only real boundary in the marker, and now measured against the UNCLAMPED spine ground',
  },
  {
    name: 'flag-superseded ink on its own tint over glass',
    token: '--ev-flag-superseded',
    bgToken: '--ev-flag-superseded-bg',
    against: 'glass',
    min: AA_TEXT,
    why: 'text: the ⚑ "Draft on superseded base" chip',
  },
  {
    name: 'accent-positive ink on its own tint over glass',
    token: '--ev-accent-positive',
    bgToken: '--ev-accent-positive-bg',
    against: 'glass',
    min: AA_TEXT,
    why: 'text: inspector binding source tags, wizard schema-signal chips, graph cap count',
  },
  {
    name: 'accent-positive ink at micro-3 (7.5px) on its own tint over glass',
    token: '--ev-accent-positive',
    bgToken: '--ev-accent-positive-bg',
    against: 'glass',
    min: AA_TEXT,
    why: 'micro-3 is NORMAL text for WCAG — the 3:1 large-text exemption needs ≥18.66px bold / 24px, so 7.5px binding source tags carry the full 4.5:1. Byte-identical to the row above by design: micro sizing does not relax the threshold, and this row exists so removing it is a visible decision',
  },
  {
    name: 'micro-safe muted text vs the surface tier',
    token: '--ev-micro-muted',
    against: 'glass',
    min: AA_TEXT,
    why: 'text: the muted tier at micro-1 (notes, provenance, rtag, legend labels) and micro-2 (table th, group headers, filter-bar labels). Exists because --color-text-tertiary, which the DESIGN Colors table maps the muted #8a8fa3 to, fails 4.5:1 over the surface tier in 16 of 28 theme × mode combos',
  },
  // The categorical ramp: a map pin's outer category ring
  // and a timeline bar's border both sit ON the marker ground, so each step carries the
  // same non-text obligation as the pin ring — and against the same unclamped ground.
  ...Array.from({ length: EV_CATEGORY_COUNT }, (_, index) => ({
    name: `category ramp step ${index + 1} vs the marker ground`,
    token: `--ev-cat-${index + 1}`,
    against: 'markerGround' as const,
    min: NON_TEXT_MIN,
    why: 'non-text: a pin category ring / a timeline bar border; the category LABEL is always text-text beside it, so colour is never the only cue',
  })),
];

/** Every `--ev-*` var `deriveFeatureTokens` is contracted to emit. */
const EV_TOKENS = [
  '--ev-selection',
  '--ev-graph-node-label',
  '--ev-graph-edge-label',
  '--ev-marker-ground',
  '--ev-pin-ring',
  '--ev-flag-superseded',
  '--ev-flag-superseded-bg',
  '--ev-accent-positive',
  '--ev-accent-positive-bg',
  '--ev-micro-muted',
  '--ev-cat-1',
  '--ev-cat-2',
  '--ev-cat-3',
  '--ev-cat-4',
  '--ev-cat-5',
] as const;

describe('Entity-view feature tokens (--ev-*) meet their role obligation', () => {
  it.each(FEATURE_TOKEN_ROWS)('$name ($min:1 — $why)', (row) => {
    for (const [themeName, mode, reduceEffects] of themeModeEffects) {
      const tiers = surfaceTiers(themeName, mode, reduceEffects);
      const base =
        row.against === 'background'
          ? tiers.colors.background
          : row.against === 'surface'
            ? tiers.colors.surface
            : row.against === 'elevated'
              ? tiers.elevated
              : row.against === 'glass'
                ? tiers.glass
                : tiers.css['--ev-marker-ground'];
      const backdrop = row.bgToken ? compositeOver(tiers.css[row.bgToken], base) : base;
      const value = tiers.css[row.token];

      expect(value, `${themeName}/${mode}: ${row.token} emitted`).toBeTruthy();
      expect(
        contrastRatio(value, backdrop),
        `${themeName}/${mode}/reduce=${reduceEffects}: ${row.token} ${value} vs ${row.against} ${backdrop}`
      ).toBeGreaterThanOrEqual(row.min);
    }
  });

  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): every contracted --ev-* var is emitted',
    (themeName, mode, reduceEffects) => {
      const { css } = surfaceTiers(themeName, mode, reduceEffects);
      for (const token of EV_TOKENS) {
        expect(css[token], `${themeName}/${mode}: ${token}`).toBeTruthy();
      }
    }
  );

  it('marker-ground ships the design-system spec seed unclamped in both modes', () => {
    // The counterpart to the deleted vs-background row: a ground with no
    // self-contrast obligation must reach the page as the AUTHORED slate-100
    // inset / dark slab, not as the mid-grey a 3:1 clamp produced.
    for (const [mode, seed] of [
      ['light', '#f1f5f9'],
      ['dark', '#0f1524'],
    ] as const) {
      for (const themeName of themeNames) {
        for (const reduceEffects of [false, true]) {
          const { css } = surfaceTiers(themeName, mode, reduceEffects);
          expect(
            css['--ev-marker-ground'],
            `${themeName}/${mode}/reduce=${reduceEffects}: marker ground`
          ).toBe(seed);
        }
      }
    }
  });

  it('index.css carries first-paint fallbacks for every theme-derived --ev-* / -ink var in both modes', () => {
    const root = cssRuleBlock(':root');
    const light = cssRuleBlock(':root.light');
    for (const token of Object.keys(
      resolveToCSS(resolveTheme({ tier: 'builtin', theme: builtInThemes.aurora }, 'dark', false))
    ).filter((k) => k.startsWith('--ev-') || k.endsWith('-ink'))) {
      expect(root, `${token} :root fallback`).toContain(`${token}:`);
      expect(light, `${token} :root.light fallback`).toContain(`${token}:`);
    }
  });

  it('the index.css ink fallbacks match what resolveToCSS derives for aurora', () => {
    // First paint runs on the :root / :root.light literals, so a drift between
    // them and the derivation is a flash of an unclamped (invisible) glyph.
    for (const [mode, selector] of [
      ['dark', ':root'],
      ['light', ':root.light'],
    ] as const) {
      const block = cssRuleBlock(selector);
      const { css } = surfaceTiers('aurora', mode);
      for (const { inkVar } of IDENTITY_INK_ROWS) {
        const declared = new RegExp(`${inkVar}:\\s*([^;]+);`).exec(block)?.[1];
        expect(declared, `${selector} ${inkVar}`).toBe(css[inkVar]);
      }
      const muted = new RegExp(`--ev-micro-muted:\\s*([^;]+);`).exec(block)?.[1];
      expect(muted, `${selector} --ev-micro-muted`).toBe(css['--ev-micro-muted']);
    }
  });
});

describe('Micro type scale', () => {
  const fontSize = (tailwindConfig.theme?.extend as Record<string, unknown> | undefined)
    ?.fontSize as Record<string, [string, Record<string, string>]> | undefined;

  it.each([
    ['micro-1', '0.59375rem', '0.875rem', '0.02em', 9.5],
    ['micro-2', '0.53125rem', '0.75rem', '0.09em', 8.5],
    ['micro-3', '0.46875rem', '0.6875rem', '0.04em', 7.5],
  ])(
    'text-%s is declared as %s (= %s line-height, %s tracking) — rem so zoom still scales it',
    (tier, size, lineHeight, letterSpacing, px) => {
      const entry = fontSize?.[tier as string];
      expect(entry, `theme.extend.fontSize['${tier}']`).toBeDefined();
      expect(entry?.[0]).toBe(size);
      expect(entry?.[1]?.lineHeight).toBe(lineHeight);
      expect(entry?.[1]?.letterSpacing).toBe(letterSpacing);
      // rem, not px: the spine's px values divided by the 16px root size.
      expect(parseFloat(String(size)) * 16).toBeCloseTo(px as number, 5);
    }
  );

  /**
   * The Tailwind wiring is half of what makes the ink clamp real. A component
   * reaches for `text-identity-episode` first, so the BARE name has to resolve
   * the clamped ink; the raw hue is available under an explicit `-raw` suffix
   * for tints and fills. Getting this backwards ships the failing value while
   * the gate passes — which is exactly what this row now prevents.
   */
  it('the identity group maps bare names to the INK and `-raw` names to the raw hue', () => {
    const colors = (tailwindConfig.theme?.extend as Record<string, unknown> | undefined)
      ?.colors as Record<string, Record<string, string>>;
    for (const slug of IDENTITY_SLUGS) {
      expect(colors.identity?.[slug], `identity-${slug} must be the ink`).toBe(
        `var(${identityInkVar(slug)})`
      );
      expect(colors.identity?.[`${slug}-raw`], `identity-${slug}-raw must be the raw hue`).toBe(
        `var(${identityHueVar(slug)})`
      );
    }
    expect(colors.identity?.asset).toBe(`var(${ASSET_KIND_INK_VAR})`);
    expect(colors.identity?.['asset-raw']).toBe(`var(${ASSET_KIND_HUE_VAR})`);
    // No bare identity utility may resolve a raw hue.
    for (const [name, value] of Object.entries(colors.identity ?? {})) {
      if (name.endsWith('-raw')) continue;
      expect(value, `identity-${name}`).toMatch(/-ink\)$/);
    }
  });

  it('the ev color group covers every emitted --ev-* var', () => {
    const colors = (tailwindConfig.theme?.extend as Record<string, unknown> | undefined)
      ?.colors as Record<string, Record<string, string>>;
    const exposed = new Set(Object.values(colors.ev ?? {}));
    for (const token of EV_TOKENS) {
      expect(exposed, `${token} exposed in the ev group`).toContain(`var(${token})`);
    }
  });

  /**
   * A type tier carries no color of its own, so what a gate CAN prove is that
   * the pairings the spine specifies for each tier are AA. micro-3's pairing
   * (accent-positive on its tint) is covered by FEATURE_TOKEN_ROWS above; this
   * covers the OTHER pairing the spine mandates for micro-1 (notes, provenance,
   * `rtag`, legend labels) and micro-2 (table `th`, group headers, filter-bar
   * labels) — secondary AND muted.
   *
   * The muted half is asserted through `--ev-micro-muted`, not
   * `--color-text-tertiary`: the platform tertiary token is the one the design system
   * Colors table maps muted `#8a8fa3` to, and it FAILS this row in 16 of 28
   * theme × mode combos (aurora light 2.96, frost light 3.04, mist light 3.11).
   * It is a shared platform token used well outside this feature, so it is not
   * clampable here — hence a micro-safe sibling that is.
   */
  it.each(themeModeEffects)(
    '%s / %s (reduceEffects=%s): both micro-1 / micro-2 pairings — secondary AND muted — are AA over the surface tier',
    (themeName, mode, reduceEffects) => {
      const { colors, glass, css } = surfaceTiers(themeName, mode, reduceEffects);
      expect(
        contrastRatio(colors.textSecondary, glass),
        `${themeName}/${mode}/reduce=${reduceEffects}: textSecondary ${colors.textSecondary} over surface ${glass}`
      ).toBeGreaterThanOrEqual(AA_TEXT);
      expect(
        contrastRatio(css['--ev-micro-muted'], glass),
        `${themeName}/${mode}/reduce=${reduceEffects}: --ev-micro-muted ${css['--ev-micro-muted']} over surface ${glass}`
      ).toBeGreaterThanOrEqual(AA_TEXT);
    }
  );

  /**
   * The negative half of the rule, asserted so it cannot be quietly forgotten:
   * `text-text-tertiary` is NOT usable below `text-xs`. Documented in
   * tailwind.config.ts, theme-tokens.ts and deriveFeatureTokens; pinned here.
   */
  it('--color-text-tertiary is demonstrably NOT micro-safe (which is why --ev-micro-muted exists)', () => {
    const failures = themeModes.filter(([themeName, mode]) => {
      const { glass, css } = surfaceTiers(themeName, mode);
      return contrastRatio(compositeOver(css['--color-text-tertiary'], glass), glass) < AA_TEXT;
    });
    expect(
      failures.length,
      'if this reaches 0 the platform tertiary token became micro-safe — re-evaluate --ev-micro-muted rather than deleting this row'
    ).toBeGreaterThan(0);
    // And the replacement clears the bar in every one of those same combos.
    for (const [themeName, mode] of failures) {
      const { glass, css } = surfaceTiers(themeName, mode);
      expect(
        contrastRatio(css['--ev-micro-muted'], glass),
        `${themeName}/${mode}: --ev-micro-muted rescues a tertiary failure`
      ).toBeGreaterThanOrEqual(AA_TEXT);
    }
  });
});

describe('Contrast audit: node settings panel field tokens', () => {
  // Every built-in theme × mode × colour schema: a schema replaces the primary,
  // which is what the open-group outline is derived from.
  const schemas = COLOR_SCHEMA_PRESETS.map((p) => [p.id, p.colors.primary] as const);

  describe.each(themeNames)('theme: %s', (themeName) => {
    describe.each(modes)('mode: %s', (mode) => {
      it.each(schemas)(
        'schema %s: edge ≥ 1.9:1 and both outlines ≥ 3:1 on the card',
        (id, primary) => {
          const base = themes[themeName].colors[mode];
          const colors = primary ? { ...base, primary } : base;
          const t = deriveFieldPanelTokens(colors);
          const card = t['--field-group-card'];
          const where = `${themeName}/${mode}/${id}`;
          expect(card, `${where}: card is opaque hex`).toMatch(/^#[0-9a-f]{6}$/i);
          expect(
            contrastRatio(t['--field-box-edge'], card),
            `${where}: box edge`
          ).toBeGreaterThanOrEqual(FIELD_BOX_EDGE_MIN);
          expect(
            contrastRatio(t['--field-group-outline'], card),
            `${where}: group outline`
          ).toBeGreaterThanOrEqual(FIELD_OUTLINE_MIN);
          expect(
            contrastRatio(t['--field-group-problem-outline'], card),
            `${where}: problem outline`
          ).toBeGreaterThanOrEqual(FIELD_OUTLINE_MIN);
        }
      );
    });
  });

  it('keeps an outline already at 3:1 unchanged (aurora dark primary)', () => {
    const t = deriveFieldPanelTokens(themes.aurora.colors.dark);
    expect(t['--field-group-outline'].toLowerCase()).toBe(
      themes.aurora.colors.dark.primary.toLowerCase()
    );
  });

  it('puts the box on the lighter of background and surface in both modes', () => {
    for (const mode of modes) {
      const t = deriveFieldPanelTokens(themes.aurora.colors[mode]);
      expect(
        contrastRatio(t['--field-box-bg'], '#000000'),
        `${mode}: box lighter than card`
      ).toBeGreaterThanOrEqual(contrastRatio(t['--field-group-card'], '#000000'));
    }
  });

  it("the fixed Changed ink is readable text on both modes' page background", () => {
    const dark = cssRuleBlock(':root').match(/--changed-ink:\s*(#[0-9a-f]{6})/i)?.[1];
    const light = cssRuleBlock(':root.light').match(/--changed-ink:\s*(#[0-9a-f]{6})/i)?.[1];
    expect(dark && light, '--changed-ink declared in both modes').toBeTruthy();
    for (const themeName of themeNames) {
      expect(contrastRatio(dark!, themes[themeName].colors.dark.background)).toBeGreaterThanOrEqual(
        AA_TEXT
      );
      expect(
        contrastRatio(light!, themes[themeName].colors.light.background)
      ).toBeGreaterThanOrEqual(AA_TEXT);
    }
  });
});

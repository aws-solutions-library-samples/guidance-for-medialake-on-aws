/**
 * **Regression guard: semantic Tailwind utilities must emit CSS.**
 *
 * Background: under Tailwind v4, `tailwind.config.ts` is only loaded when
 * `index.css` contains a `@config` directive. Without it, the JS config is
 * silently ignored and every semantic-token utility (`bg-primary`,
 * `text-text`, `text-danger`, `bg-overlay-*`, `animate-*`) generates NO CSS —
 * while the app still "looks fine" because of CSS-variable inheritance.
 *
 * This test compiles the real `index.css` through the Tailwind PostCSS plugin
 * and asserts the core semantic utilities resolve to actual selectors. If the
 * `@config` wiring (or the token theme) is ever removed, this fails loudly
 * instead of shipping an app with a dead design system.
 */

/* eslint-disable no-undef */
import { describe, it, expect, beforeAll } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import postcss from 'postcss';
import tailwindcss from '@tailwindcss/postcss';

const SRC_DIR = path.resolve(__dirname, '..');
const INDEX_CSS = path.join(SRC_DIR, 'index.css');

/**
 * Utilities that MUST resolve to real CSS selectors. These are the
 * semantic tokens mandated by AGENTS.md that previously emitted nothing.
 */
const REQUIRED_UTILITIES = [
  'bg-primary',
  'text-text',
  'text-text-secondary',
  'bg-surface',
  'border-border',
  'text-danger',
  'bg-danger',
  'bg-overlay-backdrop',
  'animate-fade-in',
  // The opaque tier every floating panel uses, and the named layer it sits on.
  // Both are consumed through `surfaceClasses('overlay')` / `z-floating`, so a
  // missing token would degrade silently to a transparent card behind a node.
  'bg-surface-overlay',
  'border-surface-overlay',
  'z-floating',
  'z-chrome',
] as const;

let compiledCss = '';

/**
 * Compile an arbitrary set of utilities through the real Tailwind config.
 *
 * `@source inline(...)` force-generates the candidates, so the result reflects
 * whether the TOKEN exists rather than whether some file happens to use it.
 */
async function compileUtilities(utilities: readonly string[]): Promise<string> {
  const input = [
    `@import 'tailwindcss';`,
    `@config "${path.resolve(SRC_DIR, '..', 'tailwind.config.ts')}";`,
    `@source inline("${utilities.join(' ')}");`,
  ].join('\n');

  // Cast: pnpm hoists two postcss majors-compatible copies (via
  // @tailwindcss/postcss), producing a type-identity mismatch between
  // structurally identical Plugin types.
  const result = await postcss([tailwindcss() as postcss.AcceptedPlugin]).process(input, {
    from: INDEX_CSS,
  });
  return result.css;
}

async function compile(): Promise<string> {
  return compileUtilities(REQUIRED_UTILITIES);
}

/**
 * Does the compiled CSS contain this utility as a REAL selector?
 *
 * Exact, not `includes()`. A substring test reports a dead class alive whenever
 * it is a prefix of a live one: `.bg-surface-elevated-bg` contains the string
 * `.bg-surface-elevated`, so the check passed for `bg-surface-elevated` — the
 * very class this guard was written to catch. Verified against the real config:
 * substring=true, exact=false.
 */
function emitsSelector(css: string, utility: string): boolean {
  // A class name ends where a non-name character begins; `[\w-]` covers the rest
  // of a longer utility.
  return new RegExp(`\\.${utility.replace(/-/g, '\\-')}(?![\\w-])`).test(css);
}

describe('Semantic Tailwind utilities emit CSS', () => {
  beforeAll(async () => {
    compiledCss = await compile();
  });

  it('index.css wires the Tailwind config via @config', () => {
    const css = fs.readFileSync(INDEX_CSS, 'utf-8');
    expect(
      /@config\s+["'][^"']*tailwind\.config\.ts["']/.test(css),
      'index.css must contain a @config directive so the semantic-token theme loads under Tailwind v4'
    ).toBe(true);
  });

  it.each(REQUIRED_UTILITIES)('generates a real selector for ".%s"', (utility) => {
    // Tailwind escapes some characters (e.g. ".bg-danger\/10"), but the bare
    // class selectors under test contain no special chars, so a direct
    // ".<utility>" selector lookup is sufficient.
    const selector = `.${utility}`;
    expect(
      emitsSelector(compiledCss, utility),
      `Expected compiled CSS to contain "${selector}". The semantic-token theme is not being applied — check the @config directive in index.css.`
    ).toBe(true);
  });

  /**
   * Every `surface` utility the source actually uses must name a real token.
   *
   * The surface scale exposes `surface-elevated-bg` / `-border` / `-shadow` and
   * `surface-raised-bg` / `-border`, but NOT a bare `surface-elevated`. Seven
   * call sites had written `bg-surface-elevated`, which Tailwind silently emits
   * nothing for: the version-count pills and two chart tooltips rendered with a
   * fully transparent background (`rgba(0,0,0,0)`) over translucent glass, so
   * their text was hard to read. Nothing failed — the class simply did nothing.
   *
   * This scans the tree for the utilities in use and asserts each one compiles,
   * so the next such typo fails here instead of shipping an invisible surface.
   */
  it('every surface utility used in the source resolves to real CSS', async () => {
    const used = new Set<string>();
    const walk = (dir: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          // `test` too: THIS file names `bg-surface-elevated` in its failure
          // message as the counter-example, and the scan read its own prose as
          // usage. Fixture/example strings are not call sites.
          if (
            entry.name === 'node_modules' ||
            entry.name === '__tests__' ||
            entry.name === 'test'
          ) {
            continue;
          }
          walk(full);
          continue;
        }
        if (!/\.(tsx?|ts)$/.test(entry.name)) continue;
        const source = fs.readFileSync(full, 'utf-8');
        // Only bare utilities: `bg-[var(--surface-raised-bg)]` is arbitrary-value
        // syntax and always valid, and `bg-surface-bg/60` carries an opacity
        // modifier Tailwind resolves separately.
        for (const match of source.matchAll(/\b(?:bg|border|text)-surface(?:-[a-z-]+)?\b/g)) {
          used.add(match[0]);
        }
      }
    };
    walk(SRC_DIR);

    expect(used.size).toBeGreaterThan(0);
    const compiled = await compileUtilities([...used]);
    const dead = [...used].filter((utility) => !emitsSelector(compiled, utility));

    expect(
      dead,
      `These surface utilities are used in the source but emit NO CSS, so they render as ` +
        `transparent/unstyled. Check them against the \`surface\` scale in tailwind.config.ts ` +
        `(e.g. \`bg-surface-elevated\` is not a token — \`bg-surface-elevated-bg\` is).`
    ).toEqual([]);
    // Explicit budget: this test reads EVERY source file and then compiles
    // Tailwind, so its cost grows with the codebase. The 5s default was never
    // right for it — it passed only while the tree was small enough, and started
    // timing out on growth alone, which reads as a broken assertion rather than
    // an outgrown budget. The sibling tests each compile one utility and stay in
    // single-digit milliseconds.
  }, 30000);
});

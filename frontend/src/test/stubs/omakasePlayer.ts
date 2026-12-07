/**
 * Test stub for `@byomakase/omakase-player`.
 *
 * The player is browser-only (HLS video + canvas) and is never initialised
 * under jsdom, so tests alias the package to this stub via `vitest.config.ts`.
 * (Before v1.1.0 the alias was also required for module resolution: the
 * package declared a nonexistent CJS `main` entry with no `exports` map.
 * v1.1.0 ships a proper `module` entry, but the browser-only rationale
 * stands.) Only the enums referenced at module scope by consumers are
 * provided; the dynamic-import code path is not exercised in the test
 * environment.
 */

export const ChromingTheme = {
  CHROMELESS: 'chromeless',
  OMAKASE: 'omakase',
  DEFAULT: 'default',
  STAMP: 'stamp',
} as const;

export const ControlBarVisibility = {
  ENABLED: 'enabled',
  DISABLED: 'disabled',
  FULLSCREEN_ONLY: 'fullscreen-only',
} as const;

export const TimedItemTemporalType = {
  MOMENT: 'MOMENT',
  SPAN: 'SPAN',
  SPAN_START: 'SPAN_START',
  SPAN_END: 'SPAN_END',
} as const;

export class OmakasePlayer {}

export default {};

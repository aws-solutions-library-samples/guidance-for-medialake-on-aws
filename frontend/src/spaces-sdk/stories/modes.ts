/**
 * The four looks every Spaces SDK story is checked in: light and dark, glass (full effects)
 * and solid (reduced effects). They set the preview toolbar's own globals, as the shell
 * primitives' stories do.
 */
export const MODES = {
  DarkGlass: { mode: 'dark', reduceEffects: 'off' },
  DarkSolid: { mode: 'dark', reduceEffects: 'on' },
  LightGlass: { mode: 'light', reduceEffects: 'off' },
  LightSolid: { mode: 'light', reduceEffects: 'on' },
} as const;

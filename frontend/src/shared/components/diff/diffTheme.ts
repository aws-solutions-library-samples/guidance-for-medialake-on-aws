/**
 * Bridges the central `--diff-*` CSS tokens (see index.css) into a Monaco
 * editor theme. Monaco needs concrete `#rrggbbaa` colors, so each token is
 * resolved at runtime (evaluating `var()` / `color-mix()`) and converted to
 * hex. Re-derive whenever the app theme changes.
 */

import type { Monaco } from '@monaco-editor/react';
import { TRANSPARENT, isDarkMode, resolveToRgb, rgbToHex8 } from '../editor/cssColor';

export const DIFF_THEME_NAME = 'medialake-diff';

const TOKENS = {
  bg: '--diff-bg',
  fg: '--diff-fg',
  gutter: '--diff-gutter-fg',
  border: '--diff-border',
  addedLine: '--diff-added-line-bg',
  addedGlyph: '--diff-added-glyph-bg',
  removedLine: '--diff-removed-line-bg',
  removedGlyph: '--diff-removed-glyph-bg',
  selection: '--diff-selection-bg',
} as const;

type DiffColorKey = keyof typeof TOKENS;
export type DiffColors = Record<DiffColorKey, string>;

/** Read the central `--diff-*` tokens off `:root` and convert to Monaco hex8. */
export function resolveDiffColors(): DiffColors {
  const root = getComputedStyle(document.documentElement);
  const out = {} as DiffColors;
  (Object.keys(TOKENS) as DiffColorKey[]).forEach((key) => {
    out[key] = rgbToHex8(resolveToRgb(root.getPropertyValue(TOKENS[key]).trim()));
  });
  return out;
}

/** Define (or redefine) the shared diff theme from the current token values. */
export function defineDiffTheme(monaco: Monaco, colors: DiffColors): void {
  monaco.editor.defineTheme(DIFF_THEME_NAME, {
    base: isDarkMode() ? 'vs-dark' : 'vs',
    inherit: true,
    rules: [],
    colors: {
      'editor.background': colors.bg,
      'editor.foreground': colors.fg,
      'editorLineNumber.foreground': colors.gutter,
      'editorLineNumber.activeForeground': colors.fg,
      'editorGutter.background': TRANSPARENT,
      'editorOverviewRuler.border': TRANSPARENT,
      'editor.lineHighlightBackground': TRANSPARENT,
      'editor.lineHighlightBorder': TRANSPARENT,
      'editorIndentGuide.background': TRANSPARENT,
      'editor.selectionBackground': colors.selection,
      'diffEditor.border': colors.border,
      'diffEditor.insertedLineBackground': colors.addedLine,
      'diffEditor.insertedTextBackground': colors.addedGlyph,
      'diffEditor.removedLineBackground': colors.removedLine,
      'diffEditor.removedTextBackground': colors.removedGlyph,
      'editorGutter.insertedBackground': colors.addedGlyph,
      'editorGutter.deletedBackground': colors.removedGlyph,
    },
  });
}

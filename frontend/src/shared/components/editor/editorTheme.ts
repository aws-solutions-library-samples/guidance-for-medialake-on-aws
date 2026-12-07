/**
 * Bridges the central semantic color tokens (see index.css) into the shared
 * Monaco editor theme — chrome AND syntax.
 *
 * Every color here is a design token, resolved at runtime and re-derived when
 * the app theme changes, so the editor follows theme switches like any other
 * component instead of shipping Monaco's stock `vs`/`vs-dark` palette:
 *
 * - **Chrome** maps to the same token families the component system uses:
 *   text/`--color-text*`, selection/`--color-primary-subtle` (the one
 *   definition every selected-state wash derives from), hover- and popup
 *   surfaces from the level-2 raised-surface tokens (an editor widget is an
 *   opaque object resting on glass, exactly what those tokens describe).
 *   The background stays TRANSPARENT on purpose: the `CodeEditor` wrapper owns
 *   the input-well chrome via `surfaceClasses('input')`, so background, border,
 *   focus and invalid states come from one place — the same place every other
 *   form field gets them.
 * - **Diagnostics** use the status-tier `*-raw` inks: squiggles are glyphs,
 *   redundant with the message text, which is precisely what the raw (vivid)
 *   half of each tier pair is reserved for.
 * - **Syntax** draws from the semantic palette: JSON keys read as the primary
 *   accent, values as contrast-corrected `*-ink` tones. The rule set is small
 *   and closed — enough for the JSON/markdown/sql the shared editor is asked
 *   to render, without inventing a parallel syntax-color system the theme
 *   catalog does not govern.
 */

import type { Monaco } from '@monaco-editor/react';
import { TRANSPARENT, isDarkMode, resolveTokenToHex8 } from './cssColor';

export const EDITOR_THEME_NAME = 'medialake-editor';

/** Central tokens the editor theme is derived from — chrome half. */
const CHROME_TOKENS = {
  fg: '--color-text',
  fgMuted: '--color-text-secondary',
  fgFaint: '--color-text-tertiary',
  border: '--color-border',
  selection: '--color-primary-subtle',
  selectionInactive: '--color-surface-variant',
  cursor: '--color-primary',
  widgetBg: '--surface-raised-bg',
  widgetBorder: '--surface-raised-border',
  listHover: '--color-surface-variant',
  error: '--tier-danger-raw',
  warning: '--tier-warning-raw',
  info: '--tier-moving-raw',
} as const;

/** Central tokens the editor theme is derived from — syntax half. */
const SYNTAX_TOKENS = {
  key: '--color-primary-text',
  string: '--tier-success-ink',
  number: '--color-secondary-text',
  keyword: '--color-accent',
  comment: '--color-text-tertiary',
  delimiter: '--color-text-secondary',
  type: '--color-code',
} as const;

type ChromeKey = keyof typeof CHROME_TOKENS;
type SyntaxKey = keyof typeof SYNTAX_TOKENS;
export type EditorColors = Record<ChromeKey | SyntaxKey, string>;

/** Read the central tokens off `:root` and convert to Monaco hex8. */
export function resolveEditorColors(): EditorColors {
  const out = {} as EditorColors;
  (Object.entries(CHROME_TOKENS) as [ChromeKey, string][]).forEach(([key, token]) => {
    out[key] = resolveTokenToHex8(token);
  });
  (Object.entries(SYNTAX_TOKENS) as [SyntaxKey, string][]).forEach(([key, token]) => {
    out[key] = resolveTokenToHex8(token);
  });
  return out;
}

/** Monaco token rules take bare `RRGGBB` — no `#`, no alpha channel. */
function ruleHex(hex8: string): string {
  return hex8.replace('#', '').slice(0, 6);
}

/** Define (or redefine) the shared editor theme from the current token values. */
export function defineEditorTheme(monaco: Monaco, colors: EditorColors): void {
  monaco.editor.defineTheme(EDITOR_THEME_NAME, {
    base: isDarkMode() ? 'vs-dark' : 'vs',
    inherit: true,
    rules: [
      // JSON: keys are the accent, values carry the contrast-corrected inks.
      { token: 'string.key.json', foreground: ruleHex(colors.key) },
      { token: 'string.value.json', foreground: ruleHex(colors.string) },
      // Generic languages (markdown, sql, plaintext-adjacent) reuse the same
      // closed palette rather than growing per-language colors.
      { token: 'string', foreground: ruleHex(colors.string) },
      { token: 'number', foreground: ruleHex(colors.number) },
      { token: 'keyword', foreground: ruleHex(colors.keyword) },
      { token: 'comment', foreground: ruleHex(colors.comment), fontStyle: 'italic' },
      { token: 'delimiter', foreground: ruleHex(colors.delimiter) },
      { token: 'type', foreground: ruleHex(colors.type) },
    ],
    colors: {
      // The CodeEditor wrapper owns the input-well background/border/focus via
      // surfaceClasses('input') — painting a second background here would put
      // an un-themed rectangle inside a themed well.
      'editor.background': TRANSPARENT,
      'editor.foreground': colors.fg,
      'editorCursor.foreground': colors.cursor,
      'editorLineNumber.foreground': colors.fgFaint,
      'editorLineNumber.activeForeground': colors.fgMuted,
      'editorGutter.background': TRANSPARENT,
      'editor.lineHighlightBackground': TRANSPARENT,
      'editor.lineHighlightBorder': TRANSPARENT,
      'editor.selectionBackground': colors.selection,
      'editor.inactiveSelectionBackground': colors.selectionInactive,
      'editorIndentGuide.background': colors.border,
      'editorBracketMatch.border': colors.cursor,
      // Squiggles — the raw (vivid) tier inks, as for any status glyph.
      'editorError.foreground': colors.error,
      'editorWarning.foreground': colors.warning,
      'editorInfo.foreground': colors.info,
      // Hover cards / suggest widget: level-2 raised surfaces on glass.
      'editorWidget.background': colors.widgetBg,
      'editorWidget.border': colors.widgetBorder,
      'editorHoverWidget.background': colors.widgetBg,
      'editorHoverWidget.border': colors.widgetBorder,
      'editorSuggestWidget.background': colors.widgetBg,
      'editorSuggestWidget.border': colors.widgetBorder,
      'editorSuggestWidget.selectedBackground': colors.selection,
      'list.hoverBackground': colors.listHover,
      'list.focusBackground': colors.selection,
      'scrollbarSlider.background': colors.selectionInactive,
      'scrollbarSlider.hoverBackground': colors.selection,
    },
  });
}

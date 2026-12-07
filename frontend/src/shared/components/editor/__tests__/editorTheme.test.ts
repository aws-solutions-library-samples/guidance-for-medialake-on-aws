/**
 * The editor theme's contract with the design system.
 *
 * `defineEditorTheme` is the seam where central tokens become a Monaco theme, and
 * these tests pin the properties that keep it tied to the component system rather
 * than drifting back to a hand-maintained palette: the background stays
 * transparent (the CodeEditor wrapper owns the input well), every syntax rule's
 * color comes from the resolved token set and is bare RRGGBB (Monaco rejects `#`
 * and ignores alpha in token rules), and the base flips with the app's dark class.
 *
 * `resolveEditorColors` itself is exercised only for shape: jsdom does not
 * evaluate `var()` chains, so real color resolution is a browser concern — the
 * DiffViewer's identically-built resolver has carried that in production.
 */

import { describe, expect, it, vi, afterEach } from 'vitest';
import type { Monaco } from '@monaco-editor/react';
import {
  EDITOR_THEME_NAME,
  defineEditorTheme,
  resolveEditorColors,
  type EditorColors,
} from '../editorTheme';

const COLORS: EditorColors = {
  fg: '#f1f5f9ff',
  fgMuted: '#cbd5e1ff',
  fgFaint: '#cbd5e1bf',
  border: '#334155ff',
  selection: '#2563eb29',
  selectionInactive: '#ffffff0f',
  cursor: '#2563ebff',
  widgetBg: '#262938eb',
  widgetBorder: '#ffffff1a',
  listHover: '#ffffff0f',
  error: '#f87171ff',
  warning: '#facc15ff',
  info: '#60a5faff',
  key: '#60a5faff',
  string: '#6ee7a0ff',
  number: '#a78bfaff',
  keyword: '#22d3eeff',
  comment: '#cbd5e1bf',
  delimiter: '#cbd5e1ff',
  type: '#7dd3fcff',
};

type ThemeData = {
  base: string;
  rules: { token: string; foreground?: string; fontStyle?: string }[];
  colors: Record<string, string>;
};

function define(): ThemeData {
  const defineTheme = vi.fn();
  const monaco = { editor: { defineTheme } } as unknown as Monaco;
  defineEditorTheme(monaco, COLORS);
  expect(defineTheme).toHaveBeenCalledWith(EDITOR_THEME_NAME, expect.anything());
  return defineTheme.mock.calls[0][1] as ThemeData;
}

afterEach(() => {
  document.documentElement.classList.remove('dark');
});

describe('defineEditorTheme', () => {
  it('keeps the editor background transparent — the wrapper owns the input well', () => {
    const theme = define();
    expect(theme.colors['editor.background']).toBe('#00000000');
    expect(theme.colors['editorGutter.background']).toBe('#00000000');
  });

  it('every syntax rule is bare RRGGBB from the resolved token set', () => {
    const theme = define();
    const palette = new Set(Object.values(COLORS).map((c) => c.replace('#', '').slice(0, 6)));
    expect(theme.rules.length).toBeGreaterThan(0);
    for (const rule of theme.rules) {
      // Monaco token rules take no '#' and no alpha channel.
      expect(rule.foreground).toMatch(/^[0-9a-f]{6}$/);
      expect(palette).toContain(rule.foreground);
    }
  });

  it('JSON keys and values are distinguishable', () => {
    const theme = define();
    const byToken = Object.fromEntries(theme.rules.map((r) => [r.token, r.foreground]));
    expect(byToken['string.key.json']).toBeDefined();
    expect(byToken['string.value.json']).toBeDefined();
    expect(byToken['string.key.json']).not.toBe(byToken['string.value.json']);
  });

  it('diagnostic squiggles carry the status-tier inks', () => {
    const theme = define();
    expect(theme.colors['editorError.foreground']).toBe(COLORS.error);
    expect(theme.colors['editorWarning.foreground']).toBe(COLORS.warning);
    expect(theme.colors['editorInfo.foreground']).toBe(COLORS.info);
  });

  it('follows the app color mode for the Monaco base theme', () => {
    expect(define().base).toBe('vs');
    document.documentElement.classList.add('dark');
    expect(define().base).toBe('vs-dark');
  });
});

describe('resolveEditorColors', () => {
  it('returns a hex8 value for every token the theme consumes', () => {
    const resolved = resolveEditorColors();
    expect(Object.keys(resolved).sort()).toEqual(Object.keys(COLORS).sort());
    for (const value of Object.values(resolved)) {
      expect(value).toMatch(/^#[0-9a-f]{8}$/);
    }
  });
});

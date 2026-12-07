/**
 * DiffViewer — shared, theme-aware Monaco diff editor (GitHub-PR style).
 *
 * Reusable across Media Lake wherever a text/code/JSON diff is needed. Colors
 * come from the central `--diff-*` tokens (see index.css) and follow the active
 * theme; the only non-token value is the monospace font stack, which Monaco
 * requires as a concrete family for glyph measurement.
 */

import { useCallback, useEffect, useRef } from 'react';
import { DiffEditor, type Monaco } from '@monaco-editor/react';
import { Spinner } from '@/shared/components/ui/primitives';
import { setupMonaco } from '../editor/monacoSetup';
import { DIFF_THEME_NAME, defineDiffTheme, resolveDiffColors } from './diffTheme';

setupMonaco();

// Monaco measures glyphs itself, so it needs a concrete font family (not a CSS
// var). Mirrors a standard system monospace stack.
const MONO_FONT =
  'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace';

export interface DiffViewerProps {
  /** Left / "before" content. */
  original: string;
  /** Right / "after" content. */
  modified: string;
  /** Monaco language id (e.g. 'json', 'markdown', 'plaintext'). */
  language?: string;
  /** Side-by-side (default) vs inline unified diff. */
  sideBySide?: boolean;
  /** Editor height (number = px). Parent must be sized when using '100%'. */
  height?: number | string;
  className?: string;
}

export function DiffViewer({
  original,
  modified,
  language = 'plaintext',
  sideBySide = true,
  height = '100%',
  className,
}: DiffViewerProps) {
  const monacoRef = useRef<Monaco | null>(null);

  const applyTheme = useCallback((monaco: Monaco) => {
    defineDiffTheme(monaco, resolveDiffColors());
    monaco.editor.setTheme(DIFF_THEME_NAME);
  }, []);

  const handleBeforeMount = useCallback((monaco: Monaco) => {
    monacoRef.current = monaco;
    defineDiffTheme(monaco, resolveDiffColors());
  }, []);

  const handleMount = useCallback(
    (_editor: unknown, monaco: Monaco) => {
      monacoRef.current = monaco;
      applyTheme(monaco);
    },
    [applyTheme]
  );

  // Re-derive the Monaco theme when the app theme changes (class/style on <html>).
  useEffect(() => {
    const observer = new MutationObserver(() => {
      if (monacoRef.current) applyTheme(monacoRef.current);
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'style'],
    });
    return () => observer.disconnect();
  }, [applyTheme]);

  return (
    <DiffEditor
      className={className}
      height={height}
      language={language}
      original={original}
      modified={modified}
      theme={DIFF_THEME_NAME}
      beforeMount={handleBeforeMount}
      onMount={handleMount}
      loading={<Spinner size="lg" />}
      keepCurrentOriginalModel
      keepCurrentModifiedModel
      options={{
        renderSideBySide: sideBySide,
        readOnly: true,
        domReadOnly: true,
        automaticLayout: true,
        minimap: { enabled: false },
        scrollBeyondLastLine: false,
        renderOverviewRuler: false,
        renderLineHighlight: 'none',
        guides: { indentation: false },
        fontSize: 13,
        lineNumbers: 'on',
        fontFamily: MONO_FONT,
        scrollbar: { alwaysConsumeMouseWheel: false },
        diffWordWrap: 'on',
      }}
    />
  );
}

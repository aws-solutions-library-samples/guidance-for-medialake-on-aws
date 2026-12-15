/**
 * MonacoCodeEditor — the Monaco half of {@link CodeEditor}, isolated so it can be
 * loaded lazily.
 *
 * `monacoSetup` statically imports the whole `monaco-editor` package, so any module
 * importing it drags Monaco into its own chunk. Keeping every Monaco reference
 * behind this file lets `CodeEditor` be imported statically from anywhere while the
 * editor itself only arrives when one is actually rendered.
 *
 * THEMED FROM THE CENTRAL TOKENS, NOT MONACO'S STOCK PALETTE
 *
 * The theme is `medialake-editor` (see `editorTheme.ts`), derived at runtime from
 * the same semantic tokens every other component reads — and RE-derived when the
 * app theme changes, using the same MutationObserver-on-`<html>` pattern as
 * `DiffViewer`: ThemeContext applies token values as class/style mutations on the
 * document element, so observing those is observing the theme. `defineTheme` under
 * an existing name restyles every mounted editor at once.
 *
 * Not exported from the barrel: consumers use `CodeEditor`.
 */

import { useCallback, useEffect, useImperativeHandle, useRef, type Ref } from 'react';
import Editor, { type Monaco, type OnMount } from '@monaco-editor/react';
import { setupMonaco } from './monacoSetup';
import { EDITOR_THEME_NAME, defineEditorTheme, resolveEditorColors } from './editorTheme';
import type { CodeEditorHandle } from './codeEditorHandle';

setupMonaco();

// Monaco measures glyphs itself, so it needs a concrete font family (not a CSS
// var). Mirrors DiffViewer's standard system monospace stack.
const MONO_FONT =
  'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace';

/** The members of Monaco's editor instance this component uses. */
interface MountedEditor {
  getDomNode(): HTMLElement | null;
  getSelection(): unknown;
  getPosition(): unknown;
  getModel(): {
    getValue(): string;
    getFullModelRange(): unknown;
    getOffsetAt(position: unknown): number;
  } | null;
  executeEdits(
    source: string,
    edits: { range: unknown; text: string; forceMoveMarkers?: boolean }[]
  ): boolean;
  focus(): void;
}

export interface MonacoCodeEditorProps {
  value: string;
  onChange?: (value: string) => void;
  language: string;
  height: number | string;
  readOnly?: boolean;
  ariaLabel?: string;
  /**
   * Ids of elements describing the editor — mapped onto Monaco's OWN textarea as
   * `aria-describedby`, which no editor option exposes. See the effect below.
   */
  ariaDescribedBy?: string;
  /** Show the minimap. Off by default — these editors are usually small. */
  minimap?: boolean;
  /** Optional handle for cursor-aware edits — see {@link CodeEditorHandle}. */
  handleRef?: Ref<CodeEditorHandle>;
}

export function MonacoCodeEditor({
  value,
  onChange,
  language,
  height,
  readOnly = false,
  ariaLabel,
  ariaDescribedBy,
  minimap = false,
  handleRef,
}: MonacoCodeEditorProps) {
  const monacoRef = useRef<Monaco | null>(null);
  // The editor instance, kept so the textarea can be found for aria wiring.
  // Typed structurally rather than via monaco-editor's types: only these members
  // are used, and the full type would pull Monaco's declarations into callers.
  const editorRef = useRef<MountedEditor | null>(null);

  useImperativeHandle(
    handleRef,
    (): CodeEditorHandle => ({
      insertText(text) {
        const ed = editorRef.current;
        if (!ed) return;
        const selection = ed.getSelection();
        if (!selection) return;
        ed.executeEdits('code-editor-handle', [{ range: selection, text, forceMoveMarkers: true }]);
        ed.focus();
      },
      replaceAll(text) {
        const ed = editorRef.current;
        const model = ed?.getModel();
        if (!ed || !model) return;
        ed.executeEdits('code-editor-handle', [
          { range: model.getFullModelRange(), text, forceMoveMarkers: true },
        ]);
        ed.focus();
      },
      getText() {
        return editorRef.current?.getModel()?.getValue() ?? '';
      },
      getCursorOffset() {
        const ed = editorRef.current;
        const pos = ed?.getPosition();
        const model = ed?.getModel();
        return pos && model ? model.getOffsetAt(pos) : null;
      },
      focus() {
        editorRef.current?.focus();
      },
    }),
    []
  );

  const applyTheme = useCallback((monaco: Monaco) => {
    defineEditorTheme(monaco, resolveEditorColors());
    monaco.editor.setTheme(EDITOR_THEME_NAME);
  }, []);

  const handleBeforeMount = useCallback((monaco: Monaco) => {
    monacoRef.current = monaco;
    defineEditorTheme(monaco, resolveEditorColors());
  }, []);

  const handleMount = useCallback<OnMount>(
    (editor, monaco) => {
      monacoRef.current = monaco;
      // Monaco's editor satisfies MountedEditor; the structural type keeps its
      // declarations out of every caller's chunk.
      editorRef.current = editor as unknown as MountedEditor;
      applyTheme(monaco);
    },
    [applyTheme]
  );

  // Associate the caller's description/error with the editor's INPUT.
  //
  // Monaco exposes `ariaLabel` as an editor option but nothing for
  // `aria-describedby`, and the element that must carry it is Monaco's internal
  // `textarea.inputarea` — the thing that actually takes focus. Putting the
  // attribute on our wrapper would be inert (a roleless div, same reason the
  // wrapper carries no aria-label). So set it on the textarea directly once the
  // editor is mounted, and keep it in step if the ids change.
  useEffect(() => {
    const textarea = editorRef.current?.getDomNode()?.querySelector('textarea');
    if (!textarea) return;
    if (ariaDescribedBy) {
      textarea.setAttribute('aria-describedby', ariaDescribedBy);
    } else {
      textarea.removeAttribute('aria-describedby');
    }
  }, [ariaDescribedBy, value]);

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
    <Editor
      height={height}
      language={language}
      theme={EDITOR_THEME_NAME}
      value={value}
      onChange={(next) => onChange?.(next ?? '')}
      beforeMount={handleBeforeMount}
      onMount={handleMount}
      options={{
        readOnly,
        ariaLabel,
        minimap: { enabled: minimap },
        fontSize: 13,
        fontFamily: MONO_FONT,
        scrollBeyondLastLine: false,
        automaticLayout: true,
        wordWrap: 'on',
        lineNumbers: 'on',
        tabSize: 2,
        renderLineHighlight: 'none',
        padding: { top: 8, bottom: 8 },
        // Let the surrounding panel keep scrolling once the editor reaches its
        // end, instead of trapping the wheel inside it.
        scrollbar: { alwaysConsumeMouseWheel: false },
        // Sticky scroll pins the enclosing lines at the top, painted in the
        // editor's background. That background is transparent (the wrapper owns
        // it), so the pinned lines and the lines scrolling under them overlap
        // and neither can be read.
        stickyScroll: { enabled: false },
      }}
    />
  );
}

export default MonacoCodeEditor;

/**
 * Shared code editor.
 *
 * `CodeEditor` is the entry point and is lazy internally, so it is safe to import
 * statically from anywhere. `MonacoCodeEditor` and `setupMonaco` are deliberately
 * NOT re-exported: both statically reference `monaco-editor`, so re-exporting
 * either would leave every consumer of this barrel one tree-shaking regression
 * away from bundling Monaco into its chunk — the one mistake this module is
 * arranged to prevent. The only static consumer, `DiffViewer`, imports
 * `./monacoSetup` by path from its own lazily-loaded module instead.
 */

export { CodeEditor, type CodeEditorProps } from './CodeEditor';
export { JsonEditor, isWholeReference, type JsonEditorProps } from './JsonEditor';
export type { CodeEditorHandle } from './codeEditorHandle';

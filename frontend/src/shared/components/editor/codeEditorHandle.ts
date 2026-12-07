/**
 * An optional handle onto a mounted code editor, for callers that need to edit
 * the text at the CURSOR rather than replace it through `value`.
 *
 * Kept in its own file with no Monaco import: `CodeEditor` is imported
 * statically across the app while Monaco loads lazily, and a type pulled from
 * the Monaco module would drag Monaco into every caller's chunk.
 *
 * Every edit goes through the editor's own edit path, so it lands on the undo
 * stack and fires the editor's `onChange` like typing does — which is how a
 * `JsonEditor` caller gets its parse-and-commit behaviour for free.
 */
export interface CodeEditorHandle {
  /** Replace the current selection (or insert at the caret) with `text`. */
  insertText(text: string): void;
  /** Replace the whole document with `text`, as one undoable edit. */
  replaceAll(text: string): void;
  /** The document as it is now. */
  getText(): string;
  /** Character offset of the caret, or null when the editor has never had focus. */
  getCursorOffset(): number | null;
  focus(): void;
}

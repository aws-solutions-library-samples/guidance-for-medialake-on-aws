import type { CommandResult, EditorCommand } from './commands';
import { executeCommand, isDocumentCommand } from './executor';
import { createEmptyDocument, type EditorDocument, type EditorState } from './model';

export type EditorStoreListener = (state: EditorState, result?: CommandResult) => void;

export interface EditorStoreOptions {
  doc?: EditorDocument;
  historyLimit?: number;
}

/**
 * Headless editor store: owns the document, undo/redo history, playhead and
 * selection. UI layers subscribe; all mutations flow through dispatch().
 */
export class EditorStore {
  private state: EditorState;
  private undoStack: EditorDocument[] = [];
  private redoStack: EditorDocument[] = [];
  private listeners = new Set<EditorStoreListener>();
  private readonly historyLimit: number;

  constructor(options: EditorStoreOptions = {}) {
    this.state = {
      doc: options.doc ?? createEmptyDocument(),
      playheadMs: 0,
      selection: [],
    };
    this.historyLimit = options.historyLimit ?? 200;
  }

  getState(): EditorState {
    return this.state;
  }

  getDocument(): EditorDocument {
    return this.state.doc;
  }

  subscribe(listener: EditorStoreListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /**
   * Dispatch a semantic command. Document commands are undoable; playhead and
   * selection changes are ephemeral. Returns the command result (with
   * invalidation hints) for document commands.
   */
  dispatch(command: EditorCommand): CommandResult | undefined {
    if (command.type === 'set-playhead') {
      const timeMs = Math.max(0, command.timeMs);
      this.state = { ...this.state, playheadMs: timeMs };
      this.emit();
      return undefined;
    }
    if (command.type === 'set-selection') {
      this.state = { ...this.state, selection: [...command.ids] };
      this.emit();
      return undefined;
    }
    if (isDocumentCommand(command)) {
      const result = executeCommand(this.state.doc, command);
      this.pushHistory(this.state.doc);
      this.redoStack = [];
      this.state = { ...this.state, doc: result.doc };
      this.emit(result);
      return result;
    }
    return undefined;
  }

  canUndo(): boolean {
    return this.undoStack.length > 0;
  }

  canRedo(): boolean {
    return this.redoStack.length > 0;
  }

  undo(): boolean {
    const prev = this.undoStack.pop();
    if (!prev) return false;
    this.redoStack.push(this.state.doc);
    this.state = {
      ...this.state,
      doc: prev,
      selection: this.state.selection.filter((id) => prev.clips[id] || prev.overlays[id]),
    };
    this.emit({ doc: prev, invalidation: { previewFromMs: 0 } });
    return true;
  }

  redo(): boolean {
    const next = this.redoStack.pop();
    if (!next) return false;
    this.undoStack.push(this.state.doc);
    this.state = {
      ...this.state,
      doc: next,
      selection: this.state.selection.filter((id) => next.clips[id] || next.overlays[id]),
    };
    this.emit({ doc: next, invalidation: { previewFromMs: 0 } });
    return true;
  }

  private pushHistory(doc: EditorDocument): void {
    this.undoStack.push(doc);
    if (this.undoStack.length > this.historyLimit) this.undoStack.shift();
  }

  private emit(result?: CommandResult): void {
    for (const listener of this.listeners) listener(this.state, result);
  }
}

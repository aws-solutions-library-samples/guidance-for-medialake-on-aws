/**
 * EditorStage: the editor's central column — player viewport (takes the slack),
 * transport bar, and timeline (fixed height). Must be rendered inside an
 * <EditorRuntimeProvider>. Shared by the asset-detail editor and the standalone
 * editor so both present an identical editing surface.
 */

import { useEditorRuntime } from '../hooks/EditorRuntimeContext';
import { useEditorKeyboardShortcuts } from '../hooks/useEditorKeyboardShortcuts';
import { EditorTimeline } from './EditorTimeline';
import { EditorTransportBar } from './EditorTransportBar';
import { EditorViewport } from './EditorViewport';

export function EditorStage() {
  // Premiere-style keyboard shortcuts for the existing editor actions. Mounted
  // here so both the asset-detail editor and the standalone editor get them.
  useEditorKeyboardShortcuts(useEditorRuntime());

  return (
    // Fixed-height column: player takes the slack, transport and timeline keep
    // their height — no vertical scrolling anywhere.
    <div className="flex h-full min-h-0 flex-col gap-2 overflow-hidden">
      <div className="min-h-0 flex-1">
        <EditorViewport />
      </div>
      <EditorTransportBar />
      <div className="h-48 flex-shrink-0 lg:h-56">
        <EditorTimeline />
      </div>
    </div>
  );
}

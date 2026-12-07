/**
 * PinNoteEditor — the note editor that opens next to a pin (or region) on the canvas.
 *
 * Dropping a pin used to create an empty note and leave the reviewer to find it in the
 * Notes tab, where it saved silently on blur. This editor opens at the marker with focus
 * in the text field, auto-saves with a visible state, and closes on Done or Escape.
 *
 * Rendered inside the annotation overlay; pointer events are stopped here so typing or
 * clicking in the editor never drops another pin.
 */

import { useEffect, useRef } from 'react';
import { Button, TextArea } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { Annotation } from '../../types/review';
import { useNoteAutosave } from '../../hooks/useNoteAutosave';
import { NoteSaveStatus } from './NoteSaveStatus';

const EDITOR_WIDTH = 280;

interface PinNoteEditorProps {
  reviewId: string;
  annotation: Annotation;
  /** Marker box in overlay coordinates (px). */
  anchor: { left: number; top: number; width: number; height: number };
  /** Overlay size (px), to keep the editor on screen. */
  bounds: { width: number; height: number };
  onClose: () => void;
}

export function PinNoteEditor({
  reviewId,
  annotation,
  anchor,
  bounds,
  onClose,
}: PinNoteEditorProps) {
  const { t } = useI18n(['review', 'common']);
  const { body, setBody, state, retry } = useNoteAutosave(reviewId, annotation, {
    editable: true,
  });
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    rootRef.current?.querySelector('textarea')?.focus();
  }, [annotation.annotationId]);

  // To the right of the marker, flipped left when it would run off the overlay.
  const gap = 8;
  const fitsRight = anchor.left + anchor.width + gap + EDITOR_WIDTH <= bounds.width;
  const left = fitsRight
    ? anchor.left + anchor.width + gap
    : Math.max(0, anchor.left - gap - EDITOR_WIDTH);
  const top = Math.max(0, Math.min(anchor.top, bounds.height - 180));

  return (
    <div
      ref={rootRef}
      role="dialog"
      aria-label={t('WORKSPACE.ANNOTATIONS.EDITOR_LABEL')}
      data-testid="pin-note-editor"
      className="pointer-events-auto absolute z-20 space-y-2 rounded-lg border border-border bg-[var(--surface-bg)] p-3 shadow-lg surface-elevated-backdrop"
      style={{ left, top, width: EDITOR_WIDTH }}
      onPointerDown={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        // Keep keystrokes (including tool shortcuts) inside the editor.
        e.stopPropagation();
        if (e.key === 'Escape') onClose();
      }}
    >
      <TextArea
        value={body}
        rows={3}
        aria-label={t('WORKSPACE.ANNOTATIONS.BODY_LABEL')}
        placeholder={t('WORKSPACE.ANNOTATIONS.EDITOR_PLACEHOLDER')}
        onChange={setBody}
      />
      <div className="flex items-center justify-between gap-2">
        <NoteSaveStatus state={state} onRetry={retry} />
        <Button variant="primary" size="sm" onPress={onClose}>
          {t('WORKSPACE.ANNOTATIONS.DONE')}
        </Button>
      </div>
    </div>
  );
}

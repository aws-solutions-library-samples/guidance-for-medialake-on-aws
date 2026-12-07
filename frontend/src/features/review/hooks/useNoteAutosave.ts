/**
 * useNoteAutosave — debounced note-body auto-save with a visible save state.
 *
 * Shared by the annotation card and the pin note editor so both say the same thing about
 * a save: "Saving…" while a PUT is in flight, "Saved" after it lands, and a retry when it
 * fails. (Saving used to be silent: a reviewer could not tell whether a note was kept.)
 *
 * The local body follows the server copy while there is no unsaved local edit, so a note
 * edited in one surface shows up in the other.
 */

import { useEffect, useRef, useState } from 'react';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import type { Annotation } from '../types/review';
import { useUpdateAnnotation } from '../api';

export const AUTOSAVE_DEBOUNCE_MS = 800;

export type NoteSaveState = 'idle' | 'saving' | 'saved' | 'error';

export function useNoteAutosave(
  reviewId: string,
  annotation: Annotation,
  { editable, revisionCycle }: { editable: boolean; revisionCycle?: number }
) {
  const update = useUpdateAnnotation(reviewId, revisionCycle);
  const [body, setBody] = useState(annotation.body);
  const [saved, setSaved] = useState(false);
  const lastSavedRef = useRef(annotation.body);
  const debouncedBody = useDebouncedValue(body, AUTOSAVE_DEBOUNCE_MS);

  // Adopt a newer server copy when nothing local is pending.
  useEffect(() => {
    if (body === lastSavedRef.current && annotation.body !== lastSavedRef.current) {
      lastSavedRef.current = annotation.body;
      setBody(annotation.body);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- react to the server copy only
  }, [annotation.body]);

  useEffect(() => {
    if (!editable) return;
    if (debouncedBody === lastSavedRef.current) return;
    update.mutate(
      { annotationId: annotation.annotationId, data: { body: debouncedBody } },
      {
        onSuccess: () => {
          lastSavedRef.current = debouncedBody;
          setSaved(true);
        },
      }
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fire only on debounced value change
  }, [debouncedBody, editable]);

  const edit = (next: string) => {
    setSaved(false);
    setBody(next);
  };

  const retry = () => {
    update.mutate(
      { annotationId: annotation.annotationId, data: { body } },
      {
        onSuccess: () => {
          lastSavedRef.current = body;
          setSaved(true);
        },
      }
    );
  };

  const dirty = body !== lastSavedRef.current;
  const state: NoteSaveState = update.isPending
    ? 'saving'
    : update.isError
      ? 'error'
      : dirty
        ? 'saving'
        : saved
          ? 'saved'
          : 'idle';

  return { body, setBody: edit, state, retry, update };
}

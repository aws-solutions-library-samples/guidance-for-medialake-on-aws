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

import { useEffect, useState } from 'react';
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
  const [lastSaved, setLastSaved] = useState(annotation.body);
  const debouncedBody = useDebouncedValue(body, AUTOSAVE_DEBOUNCE_MS);

  // Adopt a newer server copy when nothing local is pending.
  // Reacts to the server copy changing only.
  const [seenServerBody, setSeenServerBody] = useState(annotation.body);
  if (annotation.body !== seenServerBody) {
    setSeenServerBody(annotation.body);
    if (body === lastSaved && annotation.body !== lastSaved) {
      setLastSaved(annotation.body);
      setBody(annotation.body);
    }
  }

  useEffect(() => {
    if (!editable) return;
    if (debouncedBody === lastSaved) return;
    update.mutate(
      { annotationId: annotation.annotationId, data: { body: debouncedBody } },
      {
        onSuccess: () => {
          setLastSaved(debouncedBody);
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
          setLastSaved(body);
          setSaved(true);
        },
      }
    );
  };

  const dirty = body !== lastSaved;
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

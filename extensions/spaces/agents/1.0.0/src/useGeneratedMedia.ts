/**
 * The generated outputs of the open conversation, once each, for the Generated tab. Reads the
 * thread's `media.generated` parts through the chat's own index, so the tab shows exactly the
 * outputs the thread shows (an output that arrived in several parts is one entry, with its
 * latest status). Must render inside the chat runtime boundary.
 */
import { useMemo } from 'react';
import { useAuiState } from '@assistant-ui/react';
import {
  generatedMediaSignature,
  indexGeneratedMedia,
  parseSignature,
  viewOf,
  type GeneratedMediaEntry,
} from '@/features/chat/parts/generatedMediaIndex';

export function useGeneratedMedia(): GeneratedMediaEntry[] {
  // A selector must return an equal value for an equal state: select the string, parse here.
  const signature = useAuiState((s) => generatedMediaSignature(s.thread.messages));
  return useMemo(() => {
    const entries = parseSignature(signature);
    const index = indexGeneratedMedia(entries);
    return entries
      .map((entry) => ({ entry, view: viewOf(index, entry) }))
      .filter(({ view }) => view.show)
      .map(({ entry, view }) => ({ ...entry, jobStatus: view.jobStatus }));
  }, [signature]);
}

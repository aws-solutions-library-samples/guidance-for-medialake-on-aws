/**
 * Holds a Space id for the API client while its children are mounted, so every request made
 * under it carries `X-Space-Id`. `SpaceRoute` holds the id of a Space under `/s/`; Console's
 * frame holds `console`. Screens under the shell bar alone hold nothing and send no header.
 *
 * A layout effect runs before the passive effects of everything below, where the first
 * requests are made. Cleanup clears the id only if it is still this one, so a replaced Space's
 * late cleanup never wipes its successor.
 */
import { useLayoutEffect, type ReactNode } from 'react';
import { clearActiveSpaceId, getActiveSpaceId, setActiveSpaceId } from '@/shared/api/activeSpace';
import { getChatState } from '@/features/chat/store/chatStore';

export function ActiveSpaceId({ id, children }: { id: string; children: ReactNode }) {
  useLayoutEffect(() => {
    setActiveSpaceId(id);
    // A mark for another Space never reaches this one (a press, then this Space by another way).
    const { launchSpaceId, actions } = getChatState();
    if (launchSpaceId && launchSpaceId !== id) actions.clearLaunch();
    return () => {
      clearActiveSpaceId(id);
      // Leaving a Space ends the visit a launch press started: the mark must not reach another.
      // Checked a tick later, so React's dev-only unmount-and-remount of the same Space (which
      // sets the id again at once) does not drop it.
      queueMicrotask(() => {
        if (getActiveSpaceId() !== id) getChatState().actions.clearLaunch();
      });
    };
  }, [id]);
  return children;
}

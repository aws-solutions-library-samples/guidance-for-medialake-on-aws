/**
 * Reads the one sessions list: the user's saved places (the shell's `where:` items) and their
 * Agents chats, through `mergeSessions`. Both the launcher and the "All sessions" view call this
 * and nothing else.
 */
import { useEffect, useState } from 'react';
import { useChatActions, useChatSessions } from '@/features/chat';
import { SHELL_SPACE_ID } from '@/authorization/utils/spaceAccess';
import { useOpenableSpaces } from './openable';
import { PLACE_KEY_PREFIX } from './places';
import { useSpacePreferences } from './preferences';
import { AGENTS_SPACE_ID, mergeSessions, type SessionRow } from './sessions';

export interface Sessions {
  rows: SessionRow[];
  /** The places are still being read. */
  isLoading: boolean;
  /** The places could not be read. Chats still show; a view that must be complete says so. */
  placesFailed: boolean;
}

export function useSessions(): Sessions {
  const openable = useOpenableSpaces();
  const canOpenAgents = openable.includes(AGENTS_SPACE_ID);
  // `useChatSessions` leaves out a launch's new conversation until its first send.
  const chats = useChatSessions();
  const { loadSessions } = useChatActions();
  useEffect(() => {
    if (canOpenAgents) void loadSessions();
  }, [canOpenAgents, loadSessions]);
  const places = useSpacePreferences<unknown>(SHELL_SPACE_ID, PLACE_KEY_PREFIX);
  // shortcut: the time is read once per visit, so an open list does not age rows out; fine for a
  // page people open and leave.
  const [now] = useState(() => Date.now());
  const rows = mergeSessions({ stored: places.items, chats, openable, now });
  return { rows, isLoading: places.isLoading, placesFailed: places.isError };
}

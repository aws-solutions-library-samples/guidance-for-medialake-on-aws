/**
 * `/chat/<id>`: a user who can open Agents is sent to that session in Agents; every other user
 * keeps the full-page chat (R 13). The entry check is the Space route's own (`canOpenSpace` on
 * the user's claims, and the Space must be in this build), so the redirect never lands on a
 * "no access" screen. Which frame the page renders in is not decided here.
 */
import { useContext } from 'react';
import { Navigate } from '@tanstack/react-router';
import { UserContext } from '@/authorization';
import { canOpenSpace } from '@/authorization/utils/spaceAccess';
import { ExpandedChatPage } from '@/features/chat/components/ExpandedChatPage';
import { spaceRegistry, type SpaceRegistry } from '../registry';
import { spaceHref } from '../paths';

export const AGENTS_SPACE_ID = 'agents';

export function ChatSessionPage({
  sessionId,
  registry = spaceRegistry,
}: {
  sessionId: string;
  /** Injected in tests; the build's registry otherwise. */
  registry?: SpaceRegistry;
}) {
  const user = useContext(UserContext);
  if (registry.has(AGENTS_SPACE_ID) && canOpenSpace(user?.scopes, AGENTS_SPACE_ID)) {
    return (
      <Navigate to={spaceHref(AGENTS_SPACE_ID, encodeURIComponent(sessionId)) as never} replace />
    );
  }
  return <ExpandedChatPage sessionId={sessionId} />;
}

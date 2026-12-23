import { createFileRoute } from '@tanstack/react-router';
import { ExpandedChatPage } from '@/features/chat/components/ExpandedChatPage';
import { useLatchedReleaseFlag } from '@/features/release-flags/LatchedReleaseFlags';
import { lazySpacesModule } from '@/features/release-flags/lazySpacesModule';

// Loaded on demand: with the `spaces` release flag off no Space code is requested.
const useChatSessionPageModule = lazySpacesModule(
  () => import('@/features/spaces/components/ChatSessionPage')
);

// The expanded chat. Signed in only; the API decides who may read the session. With the
// `spaces` release flag on, a user who can open Agents is sent to the session in Agents
// (ChatSessionPage); with it off, everyone keeps the full-page chat, as on main.
export const Route = createFileRoute('/_layout/chat/$sessionId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { sessionId } = Route.useParams();
  const spaces = useLatchedReleaseFlag('spaces');
  if (!spaces) return <ExpandedChatPage sessionId={sessionId} />;
  return <LoadedChatSessionPage sessionId={sessionId} />;
}

function LoadedChatSessionPage({ sessionId }: { sessionId: string }) {
  const mod = useChatSessionPageModule();
  if (!mod) return null;
  return <mod.ChatSessionPage sessionId={sessionId} />;
}

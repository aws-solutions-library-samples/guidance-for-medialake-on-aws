import { createFileRoute } from '@tanstack/react-router';
import { ExpandedChatPage } from '@/features/chat/components/ExpandedChatPage';

// The expanded chat. Signed in only; the API decides who may read the
// session.
export const Route = createFileRoute('/_layout/chat/$sessionId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { sessionId } = Route.useParams();
  return <ExpandedChatPage sessionId={sessionId} />;
}

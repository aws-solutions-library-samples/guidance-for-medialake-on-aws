import { createFileRoute } from '@tanstack/react-router';
import { InterruptPage } from '@/features/chat/components/InterruptPage';

// The interrupt page. Signed in only; the API decides who may read the
// request.
export const Route = createFileRoute('/_layout/interrupts/$interruptId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { interruptId } = Route.useParams();
  return <InterruptPage interruptId={interruptId} />;
}

import { createFileRoute } from '@tanstack/react-router';
import { MyAgentsPage } from '@/features/agents/connections/MyAgentsPage';

// The signed-in user's connected accounts and saved default models.
export const Route = createFileRoute('/_layout/me_/agents')({
  component: MyAgentsPage,
});

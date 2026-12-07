import { createFileRoute } from '@tanstack/react-router';
import { SetupPage } from '@/features/onboarding';

// Setup checklists + sample data, inside the user guide. Static, so it wins over
// the guide's `/help/$` splat.
export const Route = createFileRoute('/_layout/help/setup')({
  component: SetupPage,
});

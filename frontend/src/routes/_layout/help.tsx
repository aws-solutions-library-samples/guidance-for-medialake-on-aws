import { createFileRoute } from '@tanstack/react-router';
import { HelpLayout } from '@/features/help';

// The user guide (extension-versioning-release-contract). No permission gate
// beyond being signed in: help is for everyone.
export const Route = createFileRoute('/_layout/help')({
  component: HelpLayout,
});

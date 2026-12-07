import { createFileRoute, redirect } from '@tanstack/react-router';

export const Route = createFileRoute('/_layout/entities')({
  beforeLoad: () => {
    // Redirect from old /entities path to new /metadata/entities path
    throw redirect({ to: '/metadata/entities' });
  },
  component: () => null,
});

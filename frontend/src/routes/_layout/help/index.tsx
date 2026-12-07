import { createFileRoute } from '@tanstack/react-router';
import { GuidePage } from '@/features/help';

export const Route = createFileRoute('/_layout/help/')({
  component: () => <GuidePage path="index" />,
});

import { createFileRoute } from '@tanstack/react-router';
import { AllCollectionsPage } from '@/features/collections/pages/AllCollectionsPage';

export const Route = createFileRoute('/_layout/collections/')({
  component: AllCollectionsPage,
});

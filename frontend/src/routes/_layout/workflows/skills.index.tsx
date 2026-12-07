import { createFileRoute } from '@tanstack/react-router';
import { lazy, Suspense } from 'react';

const SkillRegistryPage = lazy(() =>
  import('@/features/agents/components/SkillRegistryPage').then((m) => ({
    default: m.SkillRegistryPage,
  }))
);

export const Route = createFileRoute('/_layout/workflows/skills/')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <Suspense
      fallback={
        <div className="flex items-center justify-center h-full">
          <div className="animate-spin h-6 w-6 border-2 border-primary border-t-transparent rounded-full" />
        </div>
      }
    >
      <SkillRegistryPage />
    </Suspense>
  );
}

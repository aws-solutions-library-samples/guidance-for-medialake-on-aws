import { createFileRoute } from '@tanstack/react-router';
import { lazy, Suspense } from 'react';

const SkillDetailPage = lazy(() =>
  import('@/features/agents/components/SkillDetailPage').then((m) => ({
    default: m.SkillDetailPage,
  }))
);

export const Route = createFileRoute('/_layout/workflows/skills/$skillId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { skillId } = Route.useParams();
  return (
    <Suspense
      fallback={
        <div className="flex items-center justify-center h-full">
          <div className="animate-spin h-6 w-6 border-2 border-primary border-t-transparent rounded-full" />
        </div>
      }
    >
      <SkillDetailPage skillId={skillId} />
    </Suspense>
  );
}

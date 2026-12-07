import { createFileRoute } from '@tanstack/react-router';
import { GuidePage } from '@/features/help';

export const Route = createFileRoute('/_layout/help/$')({
  component: HelpSplat,
});

function HelpSplat() {
  const { _splat } = Route.useParams();
  return <GuidePage path={_splat || 'index'} />;
}

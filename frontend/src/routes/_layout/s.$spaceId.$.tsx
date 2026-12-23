import { createFileRoute } from '@tanstack/react-router';
import { SpacesOnly } from '@/features/release-flags/SpacesOnly';
import { lazySpacesModule } from '@/features/release-flags/lazySpacesModule';

// Loaded on demand: with the `spaces` release flag off no Space code is requested.
const useSpaceRouteModule = lazySpacesModule(
  () => import('@/features/spaces/components/SpaceRoute')
);

// A Space at /s/<id>/ and everything below it. Rendered in the Space frame (AppLayout picks
// the frame by path); the entry check and the lazy load happen in SpaceRoute. Only with the
// `spaces` release flag on; off, it is "Page not found".
export const Route = createFileRoute('/_layout/s/$spaceId/$')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <SpacesOnly>
      <LoadedSpaceRoute />
    </SpacesOnly>
  );
}

function LoadedSpaceRoute() {
  const { spaceId, _splat } = Route.useParams();
  const mod = useSpaceRouteModule();
  if (!mod) return null;
  return <mod.SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} />;
}

/**
 * Asset Detail Route
 *
 * Route component for viewing individual asset details.
 * Uses validated search params via Zod and route loader for data prefetching.
 * The page itself lives in `features/asset-detail/pages/AssetDetailRoutePage`.
 *
 * @requirements 1.1
 */

import { createFileRoute } from '@tanstack/react-router';
// Loader-time imports come from their own modules, NOT the feature barrel: the
// router splits the component out of this file, but anything the `loader`
// references stays in the eager route module, and importing a value through
// the barrel kept the whole asset-detail UI (and, through it, the entities
// barrel and MapLibre, ~1 MB) in the entry chunk of every page.
import { assetDetailKeys } from '@/features/asset-detail/api/keys';
import { assetDetailSearchSchema } from '@/features/asset-detail/pages/assetDetailSearchSchema';
import { fetchAsset } from '@/features/asset-detail/api/queries';
import { warmAssetPlayback } from '@/features/asset-detail/utils/warmAssetPlayback';
import {
  AssetDetailRouteError,
  AssetDetailRoutePage,
} from '@/features/asset-detail/pages/AssetDetailRoutePage';

// Kept here for the importers that read the schema through the route.
export { assetDetailSearchSchema };

export const Route = createFileRoute('/_layout/assets/$assetId')({
  validateSearch: assetDetailSearchSchema,
  loader: async ({ context: { queryClient }, params: { assetId } }) => {
    const asset = await queryClient.ensureQueryData({
      queryKey: assetDetailKeys.detail(assetId),
      queryFn: () => fetchAsset(assetId),
    });
    // Omakase only for an asset that plays in it (a video or a live source).
    warmAssetPlayback(queryClient, asset);
  },
  // The loader throws for an absent/denied asset, so a DEEP LINK never
  // reaches AssetDetailPage's own error state. The generic "Page Not Found"
  // card is about pages, not assets — AssetDetailError names both real
  // possibilities (deleted/mistyped vs no access; the API deliberately
  // answers a uniform 403 for either) and offers the way back.
  errorComponent: AssetDetailRouteError,
  component: AssetDetailRoute,
});

function AssetDetailRoute() {
  const { assetId } = Route.useParams();
  const navigate = Route.useNavigate();
  const search = Route.useSearch();
  return (
    <AssetDetailRoutePage
      assetId={assetId}
      search={search}
      navigate={navigate}
      routeId={Route.id}
    />
  );
}

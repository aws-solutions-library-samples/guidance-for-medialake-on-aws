/**
 * Library's pages: the same page components Console's route files render, mounted under
 * `/s/library/`. What a route file adds around its page (the search schema, the permission
 * gate, the error boundary) is repeated here, once per page, from the same sources.
 *
 * Each page shows the missing-scope notice only when it needs a scope the user lacks.
 */
import { useLocation } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { SearchPage } from '@/features/search/pages/SearchPage';
import { searchUrlSchema } from '@/features/search/url-state';
import { AssetsPage } from '@/features/assets/pages/AssetsPage';
import { assetsSearchSchema } from '@/features/assets/pages/assetsSearchSchema';
import {
  AssetDetailRoutePage,
  type AssetDetailSearch,
} from '@/features/asset-detail/pages/AssetDetailRoutePage';
import { assetDetailSearchSchema } from '@/features/asset-detail/pages/assetDetailSearchSchema';
import { AllCollectionsPage } from '@/features/collections/pages/AllCollectionsPage';
import { CollectionDetailRoute } from '@/features/collections/CollectionDetailRoute';
import { EntitiesPage } from '@/features/entities/pages/EntitiesPage';
import {
  entitiesSearchSchema,
  entitySearchSchema,
} from '@/features/entities/pages/entitiesSearchSchema';
import { EntityViewRoute } from '@/features/entities';
import { PageScopeNotice } from '@/features/spaces/components/PageScopeNotice';
import { usePageNavigate } from './usePageNavigate';

/** The scopes each page depends on; the notice names the ones the user lacks. */
export const PAGE_SCOPES = {
  search: ['search:read'],
  assets: ['assets:read'],
  asset: ['assets:read'],
  collections: ['collections:read'],
  collection: ['collections:read'],
  entities: ['entities:read'],
  entity: ['entities:read'],
} as const;

/** The route id of the Space route these pages are mounted under (`routes/_layout/s.$spaceId.$`). */
const SPACE_ROUTE_ID = '/_layout/s/$spaceId/$';

function useSearchOf<T>(schema: { parse: (input: unknown) => T }): T {
  const search = useLocation({ select: (l) => l.search });
  return schema.parse(search);
}

export function LibrarySearchPage() {
  const urlState = useSearchOf(searchUrlSchema);
  const navigate = usePageNavigate<typeof urlState>();
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.search} />
      <SearchPage urlState={urlState} navigate={navigate} />
    </>
  );
}

export function LibraryAssetsPage() {
  const urlState = useSearchOf(assetsSearchSchema);
  const navigate = usePageNavigate<typeof urlState>();
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.assets} />
      <RequirePermission action="read" subject="Asset">
        <AssetsPage urlState={urlState} navigate={navigate} />
      </RequirePermission>
    </>
  );
}

/** The splat is decoded, so the id compares as it is. */
const sameAsset = (splat: unknown, assetId: string) =>
  String(splat ?? '').replace(/\/+$/, '') === `assets/${assetId}`;

export function LibraryAssetPage({ assetId }: { assetId: string }) {
  const search = useSearchOf(assetDetailSearchSchema);
  const navigate = usePageNavigate<AssetDetailSearch>();
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.asset} />
      <RequirePermission action="read" subject="Asset">
        <QueryErrorResetBoundary>
          {({ reset }) => (
            <FeatureErrorBoundary feature="AssetDetail" onReset={reset}>
              <AssetDetailRoutePage
                assetId={assetId}
                search={search}
                navigate={navigate}
                routeId={SPACE_ROUTE_ID}
                isThisPage={(match) =>
                  match.routeId === SPACE_ROUTE_ID && sameAsset(match.params._splat, assetId)
                }
              />
            </FeatureErrorBoundary>
          )}
        </QueryErrorResetBoundary>
      </RequirePermission>
    </>
  );
}

export function LibraryCollectionsPage() {
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.collections} />
      <RequirePermission action="read" subject="Collection">
        <AllCollectionsPage />
      </RequirePermission>
    </>
  );
}

export function LibraryCollectionPage({ collectionId }: { collectionId: string }) {
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.collection} />
      <RequirePermission action="read" subject="Collection">
        <QueryErrorResetBoundary>
          {({ reset }) => (
            <FeatureErrorBoundary feature="CollectionDetail" onReset={reset}>
              <CollectionDetailRoute collectionId={collectionId} />
            </FeatureErrorBoundary>
          )}
        </QueryErrorResetBoundary>
      </RequirePermission>
    </>
  );
}

export function LibraryEntitiesPage() {
  const urlState = useSearchOf(entitiesSearchSchema);
  const navigate = usePageNavigate<typeof urlState>();
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.entities} />
      <EntitiesPage urlState={urlState} navigate={navigate} />
    </>
  );
}

export function LibraryEntityPage({ entityId }: { entityId: string }) {
  const search = useSearchOf(entitySearchSchema);
  const navigate = usePageNavigate<typeof search>();
  return (
    <>
      <PageScopeNotice needs={PAGE_SCOPES.entity} />
      <RequirePermission action="read" subject="Entity">
        <EntityViewRoute
          entityId={entityId}
          panelState={{
            panel: search.panel ?? null,
            activity: search.activity ?? null,
            onChange: ({ panel, activity }) =>
              void navigate({
                search: (prev) => ({
                  ...prev,
                  panel: panel ?? undefined,
                  activity: panel ? (activity ?? undefined) : undefined,
                }),
                replace: true,
              }),
          }}
        />
      </RequirePermission>
    </>
  );
}

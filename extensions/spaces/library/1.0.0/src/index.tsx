/**
 * Library: search, assets, asset detail, collections and entities for people who find and
 * watch. The pages are Console's own page components; `PathMapProvider` moves every address
 * they name under `/s/library/` (paths.ts), so nothing here links back to a Console address
 * for a page Library has.
 *
 * The path below `/s/library/` picks the page. The missing-scope notice is per page
 * (`perPageNotice`), so the shell shows none above them.
 */
import { Navigate, useLocation } from '@tanstack/react-router';
import { useSpaceT } from '@medialake/spaces-sdk/shell';
import { rawSubpath } from '@/features/spaces/paths';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';
import { LibraryLayout } from './LibraryLayout';
import {
  LibraryAssetPage,
  LibraryAssetsPage,
  LibraryCollectionPage,
  LibraryCollectionsPage,
  LibraryEntitiesPage,
  LibraryEntityPage,
  LibrarySearchPage,
} from './pages';
import { LIBRARY_PATHS, pageOf } from './paths';

/** The shell shows no notice above Library; each page shows its own. */
export const perPageNotice = true;

function Pages() {
  const t = useSpaceT();
  // Ids are read from the address: the splat has decoded `%2F` and `%25`.
  const page = pageOf(rawSubpath(useLocation({ select: (l) => l.pathname })));
  switch (page.page) {
    case 'root':
      return (
        <Navigate to="/s/$spaceId/$" params={{ spaceId: 'library', _splat: 'search' }} replace />
      );
    case 'search':
      return <LibrarySearchPage />;
    case 'assets':
      return <LibraryAssetsPage />;
    case 'asset':
      return <LibraryAssetPage key={page.id} assetId={page.id} />;
    case 'collections':
      return <LibraryCollectionsPage />;
    case 'collection':
      return <LibraryCollectionPage collectionId={page.id} />;
    case 'entities':
      return <LibraryEntitiesPage />;
    case 'entity':
      return <LibraryEntityPage entityId={page.id} />;
    case 'not-found':
      return (
        <p role="status" className="p-8 text-sm text-[var(--color-text-secondary)]">
          {t('NOT_FOUND')}
        </p>
      );
  }
}

export default function LibrarySpace() {
  return (
    <PathMapProvider map={LIBRARY_PATHS}>
      <LibraryLayout>
        <Pages />
      </LibraryLayout>
    </PathMapProvider>
  );
}

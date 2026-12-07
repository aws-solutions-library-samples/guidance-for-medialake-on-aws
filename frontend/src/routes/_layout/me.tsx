import { createFileRoute } from '@tanstack/react-router';
import { ProfilePage } from '@/features/me/components/ProfilePage';

export interface MeSearch {
  /** A download job to highlight — the deep link every download notification carries. */
  download?: string;
}

function MePage() {
  const { download } = Route.useSearch();
  return <ProfilePage focusDownloadId={download} />;
}

// /me is the canonical self-service surface (renamed from /profile).
export const Route = createFileRoute('/_layout/me')({
  validateSearch: (search: Record<string, unknown>): MeSearch => ({
    download: typeof search.download === 'string' && search.download ? search.download : undefined,
  }),
  component: MePage,
});

import { createFileRoute } from '@tanstack/react-router';

import { SearchProfilesPanel } from '@/features/settings/search-profiles/components/SearchProfilesPanel';
import { SearchProvidersPanel } from '@/features/settings/search-providers/components/SearchProvidersPanel';

/**
 * Search settings: providers first, then profiles.
 *
 * Providers above profiles because a provider is a prerequisite: a profile's
 * knowledge-base channel has nothing to retrieve through until the tenant has a
 * READY provider, and an operator setting search up reads the page top to bottom.
 */
function SearchSettingsPage() {
  return (
    <div className="space-y-10">
      <SearchProvidersPanel />
      <SearchProfilesPanel />
    </div>
  );
}

export const Route = createFileRoute('/_layout/settings/search')({
  component: SearchSettingsPage,
});

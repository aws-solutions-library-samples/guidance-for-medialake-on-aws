/**
 * Live state behind the checklists.
 *
 * Split per checklist so each set of queries mounts only for the audience that
 * may make them: a tenant admin's dashboard must not call the platform-only
 * `tenants` endpoint (403), and a platform-only operator need not pull tenant
 * lists they are not setting up. Within a checklist each read is additionally
 * gated on the matching permission. The list hooks reuse their pages' cache
 * entries, so following a checklist link costs no extra request; assets are read
 * through one small search, since there is no asset listing route.
 */

import { useConnectors } from '@/features/connectors/api';
import { useIntegrations } from '@/features/integrations/api';
import { useUsers } from '@/features/users/api/usersHooks';
import { usePipelines } from '@/features/pipelines/api';
import { useQuery } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { useTenants } from '@/features/tenants/api/tenantHooks';
import type { TourAudienceContext } from '../engine/types';
import { getTour, tourIsDone } from '../registry/registry';
import { useOnboardingSettings } from '../persistence/onboardingProgress';
import { SAMPLE_TAG } from '../api/sampleData';
import type { ChecklistSignals } from './checklists';

const STALE = 60_000;

const EMPTY: ChecklistSignals = {
  connectors: undefined,
  integrations: undefined,
  users: undefined,
  pipelines: undefined,
  assets: undefined,
  tenants: undefined,
  basicsTourDone: false,
};

const len = (q: { data?: unknown[]; isSuccess: boolean }) =>
  q.isSuccess ? (q.data?.length ?? 0) : undefined;

/** Search hits a checklist needs: enough to tell sample data from real media. */
interface ChecklistSearchPage {
  items?: Array<{ documentKind?: string; assetId?: string; tags?: string[] }>;
}

/** One page of assets that are a real candidate for "is there any media here".
 *
 *  `POST /search` is the only listing path for assets. It applies
 *  the tenant and hidden-lifecycle filters itself, so a trashed or archived asset never
 *  counts. Scoped to the asset kind, so moments of the same asset do not either. */
const CHECKLIST_ASSET_PAGE = 20;

/** The checklist's search request: one small page of assets, no moments. Exported for tests. */
export async function fetchChecklistAssets(
  post: (path: string, body: unknown) => Promise<ApiResponse<ChecklistSearchPage>>
): Promise<NonNullable<ChecklistSearchPage['items']>> {
  const response = await post('search', { pageSize: CHECKLIST_ASSET_PAGE, types: ['asset'] });
  return (response?.data?.items ?? []).filter((i) => (i.documentKind ?? 'asset') === 'asset');
}

function useChecklistAssets(enabled: boolean) {
  return useQuery({
    queryKey: ['onboarding', 'checklist-assets', CHECKLIST_ASSET_PAGE],
    queryFn: () =>
      fetchChecklistAssets((path, body) => api.post<ApiResponse<ChecklistSearchPage>>(path, body)),
    enabled,
    staleTime: STALE,
  });
}

/**
 * Assets that are not onboarding sample records. "Bring in media" means REAL media,
 * so a sample set must not tick it. A record is sample data when its id is one this
 * user loaded, or it carries the sample tag (covers sets another admin loaded).
 *
 * Reads the first page only (the checklist asks "is there any", not "how many");
 * a sample set is four records, far below a page, so it cannot hide a real asset.
 */
export function countRealAssets(items: unknown[] | undefined, sampleIds: Iterable<string>): number {
  const sample = new Set(sampleIds);
  return (items ?? []).filter((item) => {
    const a = item as { assetId?: unknown; tags?: unknown };
    if (typeof a.assetId === 'string' && sample.has(a.assetId)) return false;
    return !(Array.isArray(a.tags) && a.tags.includes(SAMPLE_TAG));
  }).length;
}

function useBasicsDone(): boolean {
  const { onboarding } = useOnboardingSettings();
  const basics = getTour('basics');
  return basics ? tourIsDone(basics, onboarding?.tours?.basics) : false;
}

/** Signals for `tenant-setup`. Mount only for tenant admins. */
export function useTenantSetupSignals(ctx: TourAudienceContext): ChecklistSignals {
  const { can } = ctx;
  const connectors = useConnectors(undefined, {
    enabled: can('list', 'Connector'),
    staleTime: STALE,
  });
  const integrations = useIntegrations(undefined, {
    enabled: can('read', 'Integration'),
    staleTime: STALE,
  });
  const pipelines = usePipelines(undefined, { enabled: can('read', 'Workflow'), staleTime: STALE });
  // Every seeded role that reads assets also holds search:read, the grant POST /search needs.
  const assets = useChecklistAssets(can('read', 'Asset'));
  // Two rows answer "is anyone else here?" without paging the whole directory.
  const users = useUsers({ pageSize: 2 });
  const basicsTourDone = useBasicsDone();
  const { onboarding } = useOnboardingSettings();
  const sampleAssetIds = onboarding?.sampleData?.assetIds ?? [];

  return {
    ...EMPTY,
    connectors: len(connectors),
    integrations: len(integrations),
    pipelines: len(pipelines),
    assets: assets.isSuccess ? countRealAssets(assets.data, sampleAssetIds) : undefined,
    users: users.isSuccess ? (users.data?.data?.items?.length ?? 0) : undefined,
    basicsTourDone,
  };
}

/** Signals for `platform-setup`. Mount only for platform admins. */
export function usePlatformSetupSignals(): ChecklistSignals {
  const tenants = useTenants();
  return { ...EMPTY, tenants: len(tenants) };
}

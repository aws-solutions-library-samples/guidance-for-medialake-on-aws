/**
 * Sample data — a small, removable starter set so a new tenant has something to
 * search, open, and organise before real media arrives.
 *
 * What it creates: a "Sample: Getting started" collection, four catalogue
 * records (image, video, audio, document) registered with `source: manual` and
 * filed into it, and two entities (a person and a location). Records are
 * registered, not uploaded: no media bytes exist, so previews show a placeholder
 * and no pipeline runs. That is said plainly in the UI rather than discovered.
 *
 * Everything is tagged `medialake-sample` and its ids are stored in the user's
 * onboarding settings, so "Remove sample data" removes exactly what was created
 * and nothing else — never a bulk delete by name or tag. Assets go to trash
 * (`POST /assets/{id}/trash`, the only way an asset is removed); collections and
 * entities are deleted.
 */

import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, meKeys } from '@/shared/api';
import type { ApiResponse } from '@/shared/api/types';
import { logger } from '@/utils/logger';
import { assetQueryKeys, readAssetRev } from '@/features/assets/api';
import { collectionQueryKeys } from '@/features/collections/api';
import { entityKeys } from '@/features/entities/api';
import { useTenantContext } from '@/features/tenants/hooks/useTenantContext';
import type { MeSettings, OnboardingSampleData } from '@/features/me/types/me.types';
import { useOnboardingSettings, useOnboardingWriter } from '../persistence/onboardingProgress';

export const SAMPLE_TAG = 'medialake-sample';

/**
 * One key (and one serial scope) for every load/remove, wherever the control is
 * rendered. The control appears in several places at once (the Setup page shows it
 * in the checklist row and its own section); without a shared lock two loads could
 * run together, and the second recorded set would orphan the first — leaving
 * records nothing can remove.
 */
const SAMPLE_MUTATION_KEY = ['onboarding', 'sample-data'] as const;
const SAMPLE_SCOPE = { id: SAMPLE_MUTATION_KEY.join(':') };

/** A sample-data load or removal is running anywhere in the app. */
export function useIsSampleDataBusy(): boolean {
  return useIsMutating({ mutationKey: SAMPLE_MUTATION_KEY }) > 0;
}

/** Thrown instead of loading a second set over a recorded one. */
export class SampleDataAlreadyLoadedError extends Error {
  constructor() {
    super('Sample data is already loaded');
    this.name = 'SampleDataAlreadyLoadedError';
  }
}

interface SampleAssetSpec {
  slug: string;
  mediaType: 'image' | 'video' | 'audio' | 'document';
  format: string;
  ext: string;
}

const SAMPLE_ASSETS: SampleAssetSpec[] = [
  { slug: 'harbour-at-dawn', mediaType: 'image', format: 'jpg', ext: 'jpg' },
  { slug: 'product-launch-teaser', mediaType: 'video', format: 'mp4', ext: 'mp4' },
  { slug: 'interview-take-03', mediaType: 'audio', format: 'wav', ext: 'wav' },
  { slug: 'brand-guidelines', mediaType: 'document', format: 'pdf', ext: 'pdf' },
];

const SAMPLE_ENTITIES = [
  { slug: 'presenter', entityTypeId: 'person', name: 'Sample: Alex Rivera' },
  { slug: 'studio', entityTypeId: 'location', name: 'Sample: Studio A' },
];

function randomSuffix(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID().slice(0, 8)
    : Math.random().toString(36).slice(2, 10);
}

/** Pull an asset id from POST /assets (created, or `no_op` for a known URI). */
function assetIdOf(payload: Record<string, unknown> | undefined): string | null {
  if (!payload) return null;
  if (typeof payload.assetId === 'string') return payload.assetId;
  const pk = (payload.location as { PK?: string } | undefined)?.PK ?? '';
  return pk.includes('#ASSET#') ? (pk.split('#').pop() ?? null) : null;
}

export interface LoadSampleDataInput {
  /**
   * Let deployed pipelines process the records. Off by default: they have no
   * media, so a matching pipeline would start and fail. Off sends
   * `suppressTriggers` on each registration, which the API only accepts from
   * someone holding `assets:suppress_triggers`; callers without it
   * must pass `true` (the UI says so before loading).
   */
  runPipelines: boolean;
  /** Localised names — the records are user-visible. */
  collectionName: string;
  collectionDescription: string;
  assetTitle: (slug: string) => string;
}

/**
 * Create the sample set. Partial failure keeps what was created (and records it)
 * so removal still cleans up; the error is rethrown for the UI to report.
 */
/**
 * The platform upload bucket's storage root. Sample records have no bytes, but every
 * Location names a root and a key, and this root admits the tenant's own keys
 * (`{area}/{tenantId}/…`), so the records sit under `samples/{tenantId}/…`.
 */
const SAMPLE_ROOT_ID = 'managed:media-assets';

async function loadSampleData(
  input: LoadSampleDataInput,
  tenantId: string
): Promise<OnboardingSampleData> {
  const run = randomSuffix();
  const created: OnboardingSampleData = {
    loadedAt: new Date().toISOString(),
    assetIds: [],
    collectionIds: [],
    entityIds: [],
  };
  try {
    const collection = await api.post<ApiResponse<{ collectionId: string }>>('collections', {
      name: input.collectionName,
      description: input.collectionDescription,
      collectionTypeId: 'default',
    });
    const collectionId = collection.data.collectionId;
    created.collectionIds.push(collectionId);

    for (const spec of SAMPLE_ASSETS) {
      const res = await api.post<ApiResponse<Record<string, unknown>>>('assets', {
        source: 'manual',
        // A per-run key: the location is the asset idempotency key, so a fixed one
        // would collide with another user's (or an earlier, removed) sample set.
        storageLocation: {
          rootId: SAMPLE_ROOT_ID,
          key: `samples/${tenantId}/${SAMPLE_TAG}/${run}/${spec.slug}.${spec.ext}`,
        },
        classification: { mediaType: spec.mediaType, format: spec.format },
        title: input.assetTitle(spec.slug),
        tags: [SAMPLE_TAG],
        ...(input.runPipelines ? {} : { suppressTriggers: true }),
      });
      const assetId = assetIdOf(res.data);
      if (!assetId) throw new Error(`sample asset ${spec.slug}: no assetId in response`);
      created.assetIds.push(assetId);
      await api.post(`collections/${collectionId}/items`, { ref: { kind: 'asset', assetId } });
    }

    for (const spec of SAMPLE_ENTITIES) {
      try {
        const res = await api.post<ApiResponse<{ entityId?: string; id?: string }>>('entities', {
          entityTypeId: spec.entityTypeId,
          name: spec.name,
          mintKey: `${SAMPLE_TAG}-${run}-${spec.slug}`,
        });
        const entityId = res.data.entityId ?? res.data.id;
        if (entityId) created.entityIds.push(entityId);
      } catch (error) {
        // Entities are a nice-to-have (the type may be disabled in this tenant).
        logger.warn('[Onboarding] Sample entity not created', { slug: spec.slug, error });
      }
    }
    return created;
  } catch (error) {
    throw Object.assign(new Error('Sample data load failed'), { cause: error, partial: created });
  }
}

/**
 * Remove exactly the recorded sample ids. A 404 counts as already gone; trashing an
 * asset that is already in trash succeeds, so a retry after a partial removal is safe.
 */
async function removeSampleData(sample: OnboardingSampleData): Promise<{ failed: number }> {
  let failed = 0;
  const attempt = async (path: string, run: () => Promise<unknown>) => {
    try {
      await run();
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (status !== 404) {
        failed += 1;
        logger.warn('[Onboarding] Sample removal failed', { path, status });
      }
    }
  };
  // Collections first so assets are not trashed out from under a live membership.
  for (const id of sample.collectionIds) {
    await attempt(`collections/${id}`, () => api.delete(`collections/${id}`));
  }
  for (const id of sample.assetIds) {
    const path = `assets/${id}/trash`;
    await attempt(path, async () =>
      api.post(path, { expectedRev: await readAssetRev(id), reason: 'Sample data removed' })
    );
  }
  for (const id of sample.entityIds) {
    await attempt(`entities/${id}`, () => api.delete(`entities/${id}`));
  }
  return { failed };
}

function useInvalidateSampleLists() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: assetQueryKeys.all });
    void queryClient.invalidateQueries({ queryKey: collectionQueryKeys.all });
    void queryClient.invalidateQueries({ queryKey: entityKeys.all });
  };
}

/** The current user's loaded sample set, if any. */
export function useSampleData(): OnboardingSampleData | null {
  return useOnboardingSettings().onboarding?.sampleData ?? null;
}

export function useLoadSampleData() {
  const queryClient = useQueryClient();
  const { saveSampleData } = useOnboardingWriter();
  const invalidate = useInvalidateSampleLists();
  const { currentTenantId } = useTenantContext();
  return useMutation<OnboardingSampleData, Error, LoadSampleDataInput>({
    mutationKey: SAMPLE_MUTATION_KEY,
    scope: SAMPLE_SCOPE,
    mutationFn: (input) => {
      // Read at RUN time (a queued load runs after the previous one recorded its set).
      const current = queryClient.getQueryData<MeSettings>(meKeys.detail('settings'));
      if (current?.onboarding?.sampleData) throw new SampleDataAlreadyLoadedError();
      if (!currentTenantId) throw new Error('Sample data needs the current tenant');
      return loadSampleData(input, currentTenantId);
    },
    onSuccess: (sample) => {
      saveSampleData(sample);
      invalidate();
      logger.info('[Onboarding] Sample data loaded', {
        assets: sample.assetIds.length,
        entities: sample.entityIds.length,
      });
    },
    onError: (error) => {
      if (error instanceof SampleDataAlreadyLoadedError) return;
      const partial = (error as { partial?: OnboardingSampleData }).partial;
      if (partial && partial.assetIds.length + partial.collectionIds.length > 0) {
        saveSampleData(partial);
        invalidate();
      }
      logger.error('[Onboarding] Sample data load failed', { message: error.message });
    },
  });
}

export function useRemoveSampleData() {
  const { saveSampleData } = useOnboardingWriter();
  const invalidate = useInvalidateSampleLists();
  return useMutation<{ failed: number }, Error, OnboardingSampleData>({
    mutationKey: SAMPLE_MUTATION_KEY,
    scope: SAMPLE_SCOPE,
    mutationFn: removeSampleData,
    onSuccess: ({ failed }) => {
      // Keep the record if anything is left, so the user can retry the removal.
      if (failed === 0) saveSampleData(null);
      invalidate();
      logger.info('[Onboarding] Sample data removed', { failed });
    },
  });
}

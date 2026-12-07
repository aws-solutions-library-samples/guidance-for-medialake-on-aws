/**
 * Whether the package a connector's events need is installed, and each of its pipelines
 * still exists.
 *
 * Read from the templates installations routes: `GET templates/installations/package/{id}`
 * (404 when the tenant has not installed it), whose `installedResources` name each
 * pipeline the package installed, then `GET pipelines/{id}` for each, because a tenant may
 * delete or edit an installed pipeline like any other. Nothing here blocks that; it only
 * says what stopped working.
 *
 * A read the caller may not make (no `templates:read`) or that fails for another reason
 * gives `unknown`, which shows no notice rather than a wrong one.
 */

import { useQueries } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import { useInstallation } from '@/features/templates/api/installations';
import type { EventPackage, EventPackagePipeline } from '../config/eventPackages';

/** What the notice reports. */
export type EventPackageState =
  | { kind: 'loading' }
  | { kind: 'unknown' }
  | { kind: 'not_installed' }
  | {
      kind: 'installed';
      /** The pipelines the package installed that are gone. */
      missing: EventPackagePipeline[];
      /** The installed pipelines' ids, by resource ref (for "View pipeline runs"). */
      pipelineIds: Record<string, string>;
    };

const PACKAGE_PLANE = 'package';

function isNotFound(error: unknown): boolean {
  return ApiError.fromUnknown(error).status === 404;
}

export function useEventPackageState(pkg: EventPackage | null): EventPackageState {
  const installation = useInstallation(PACKAGE_PLANE, pkg?.packageId ?? '', Boolean(pkg));
  const resources = installation.data?.installedResources ?? [];
  const pipelineIds: Record<string, string> = {};
  for (const pipeline of pkg?.pipelines ?? []) {
    const record = resources.find(
      (resource) =>
        resource.kind === 'pipeline' &&
        resource.resourceRef === pipeline.resourceRef &&
        resource.state !== 'removed'
    );
    if (record?.runtimeResourceId) pipelineIds[pipeline.resourceRef] = record.runtimeResourceId;
  }
  const ids = Object.values(pipelineIds);
  const pipelineReads = useQueries({
    queries: ids.map((id) => ({
      queryKey: ['connectors', 'event-package', 'pipeline', id],
      queryFn: async () => {
        try {
          await api.get(`pipelines/${encodeURIComponent(id)}`);
          return true;
        } catch (error) {
          if (isNotFound(error)) return false;
          throw error;
        }
      },
      staleTime: 60 * 1000,
      retry: false,
    })),
  });

  if (!pkg) return { kind: 'unknown' };
  if (installation.isLoading) return { kind: 'loading' };
  if (installation.isError) {
    return isNotFound(installation.error) ? { kind: 'not_installed' } : { kind: 'unknown' };
  }
  if (!installation.data?.installed) return { kind: 'not_installed' };
  if (pipelineReads.some((read) => read.isLoading)) return { kind: 'loading' };
  if (pipelineReads.some((read) => read.isError)) return { kind: 'unknown' };
  const exists = new Map(ids.map((id, index) => [id, pipelineReads[index]?.data === true]));
  const missing = pkg.pipelines.filter((pipeline) => {
    const id = pipelineIds[pipeline.resourceRef];
    return !id || !exists.get(id);
  });
  return { kind: 'installed', missing, pipelineIds };
}

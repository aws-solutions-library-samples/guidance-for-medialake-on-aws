/**
 * Self-hosted runtime models: the installed inventory, the Hugging Face import catalog,
 * and the install, upgrade, delete-version and uninstall flows.
 *
 * A Hub install is preflight → placement preview → install. The preflight vets the pinned
 * files on the server; nothing installs until the admin confirms what it showed. Every
 * mutation sends an Idempotency-Key, which the runtime API requires.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, createQueryKeys, type ApiResponse } from '@/shared/api';
import type {
  HubCatalog,
  PackageCatalogEntry,
  HubPreflight,
  HubPreflightInput,
  HubServing,
  PlacementPreview,
  RuntimeInstallation,
  RuntimeMatrix,
  RuntimePlacementPolicyBody,
} from '../types';

export const runtimeKeys = createQueryKeys<Record<string, never>>('runtime-models');

/**
 * The default Hub placement: one home member (profile `package`). The member's driver
 * and image key come from the serving profile (`serving` on the preflight); this endpoint
 * member is the fallback for a server that does not report it.
 */
export const HUB_PLACEMENT = {
  strategy: 'single',
  members: [
    {
      locationId: 'home',
      profile: 'package',
      driver: 'sagemaker-async',
      imageKey: 'sagemaker-serving-v1#amd64',
    },
  ],
} as const;

/** The single-home placement for a profile: Lambda profiles run on `lambda-container`. */
export function hubPlacement(serving?: HubServing) {
  if (!serving) return HUB_PLACEMENT;
  return {
    strategy: 'single',
    members: [
      {
        locationId: 'home',
        profile: 'package',
        driver: serving.driver,
        imageKey: serving.imageKey,
      },
    ],
  } as const;
}

const key = () => ({ headers: { 'Idempotency-Key': crypto.randomUUID() } });

export function useRuntimeInstallations() {
  return useQuery({
    queryKey: runtimeKeys.custom('installations'),
    queryFn: async () =>
      (await api.get<ApiResponse<{ items: RuntimeInstallation[] }>>('models/runtime')).data
        ?.items ?? [],
    staleTime: 15 * 1000,
    // Installs and upgrades move through several states over minutes.
    refetchInterval: (q) =>
      (q.state.data ?? []).some((i) => !['ready', 'failed', 'removed'].includes(i.status))
        ? 15 * 1000
        : false,
  });
}

export function useHubCatalog() {
  return useQuery({
    queryKey: runtimeKeys.custom('hub-catalog'),
    queryFn: async () =>
      (await api.get<ApiResponse<HubCatalog>>('models/runtime/hub-catalog')).data,
    staleTime: 60 * 1000,
  });
}

/** The built-in model packages: Demucs, All-In-One, DINOv2, Whisper and the rest. */
export function usePackageCatalog() {
  return useQuery({
    queryKey: runtimeKeys.custom('package-catalog'),
    queryFn: async () =>
      (await api.get<ApiResponse<{ items: PackageCatalogEntry[] }>>('models/runtime/packages')).data
        ?.items ?? [],
    staleTime: 60 * 1000,
  });
}

/** What installing a built-in package would run and cost; writes nothing that installs. */
export function useCreatePackagePreview() {
  return useMutation({
    mutationFn: async (entry: PackageCatalogEntry) =>
      (
        await api.post<ApiResponse<PlacementPreview>>('models/runtime/placement-previews', {
          operation: 'install',
          source: packageSource(entry),
          placement: hubPlacement(entry.serving),
        })
      ).data,
  });
}

/** Install a built-in package from an applicable preview the admin confirmed. */
export function useInstallPackage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (args: { preview: PlacementPreview; entry: PackageCatalogEntry }) =>
      (
        await api.post<ApiResponse<{ installationId: string }>>(
          'models/runtime/install',
          { previewId: args.preview.previewId, source: packageSource(args.entry) },
          key()
        )
      ).data.installationId,
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

function packageSource(entry: PackageCatalogEntry) {
  return {
    type: 'package',
    modelId: entry.modelId,
    version: entry.version,
    ...(entry.variant ? { variant: entry.variant } : {}),
  } as const;
}

/** One preflight, polled while it runs. */
export function useHubPreflight(preflightId: string | null) {
  return useQuery({
    queryKey: runtimeKeys.custom('preflight', preflightId ?? ''),
    enabled: Boolean(preflightId),
    queryFn: async () =>
      (await api.get<ApiResponse<HubPreflight>>(`models/runtime/preflights/${preflightId}`)).data,
    refetchInterval: (q) => (q.state.data?.status === 'running' ? 4000 : false),
  });
}

export function useStartHubPreflight() {
  return useMutation({
    mutationFn: async (input: HubPreflightInput) =>
      (await api.post<ApiResponse<HubPreflight>>('models/runtime/preflights', input)).data,
  });
}

/**
 * The placement preview for a passing preflight: what would run, its rate, or why not.
 * Read-only on the server (it expires unused), so it is created as soon as vetting passes.
 */
export function useCreateHubPreview() {
  return useMutation({
    mutationFn: async (args: {
      preflight: HubPreflight;
      installationId?: string;
      instanceType?: string;
    }) => {
      const { preflight, installationId, instanceType } = args;
      const body =
        preflight.operation === 'upgrade'
          ? {
              operation: 'upgrade',
              installationId,
              targetVersion: preflight.revision,
              preflightId: preflight.preflightId,
            }
          : {
              operation: 'install',
              source: {
                type: 'huggingface',
                preflightId: preflight.preflightId,
                ...(instanceType ? { instanceType } : {}),
              },
              placement: hubPlacement(preflight.serving),
            };
      return (
        await api.post<ApiResponse<PlacementPreview>>('models/runtime/placement-previews', body)
      ).data;
    },
  });
}

/** Install or upgrade from an applicable preview the admin confirmed. */
export function useCommitHubPreview() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (args: {
      preview: PlacementPreview;
      preflight: HubPreflight;
      installationId?: string;
      instanceType?: string;
    }) => {
      const { preview, preflight, installationId, instanceType } = args;
      if (preflight.operation === 'upgrade') {
        await api.post(
          `models/runtime/${installationId}/upgrade`,
          {
            previewId: preview.previewId,
            targetVersion: preflight.revision,
            preflightId: preflight.preflightId,
          },
          key()
        );
        return installationId;
      }
      const done = await api.post<ApiResponse<{ installationId: string }>>(
        'models/runtime/install',
        {
          previewId: preview.previewId,
          source: {
            type: 'huggingface',
            preflightId: preflight.preflightId,
            ...(instanceType ? { instanceType } : {}),
          },
        },
        key()
      );
      return done.data.installationId;
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

export function useUninstallRuntimeModel() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (installationId: string) =>
      api.delete(`models/runtime/${installationId}`, undefined, key()),
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

export function useDeleteRuntimeVersion() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { installationId: string; version: string }) =>
      api.delete(
        `models/runtime/${args.installationId}/versions/${encodeURIComponent(args.version)}`,
        undefined,
        key()
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

// ─── Placement changes ────────────────────────────────────
//
// Each change is a preview and then ONE mutating call naming its previewId; that call is
// the confirmation (no second confirmation exists).

export type PlacementPreviewBody =
  | { operation: 'add-deployment'; installationId: string; member: Record<string, unknown> }
  | { operation: 'remove-deployment'; installationId: string; deploymentId: string }
  | { operation: 'failover'; installationId: string; promoteLocationId: string }
  | {
      operation: 'placement-change';
      installationId: string;
      placement: RuntimePlacementPolicyBody;
    };

export function usePlacementPreview() {
  return useMutation({
    mutationFn: async (body: PlacementPreviewBody) =>
      (await api.post<ApiResponse<PlacementPreview>>('models/runtime/placement-previews', body))
        .data,
  });
}

/** Confirm a preview with its operation's mutating call. */
export function useConfirmPlacement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (args: {
      body: PlacementPreviewBody;
      preview: PlacementPreview;
      acknowledgeBudgetBreach?: boolean;
    }) => {
      const { body, preview } = args;
      const ack = args.acknowledgeBudgetBreach ? { acknowledgeBudgetBreach: true } : {};
      const base = `models/runtime/${body.installationId}`;
      if (body.operation === 'add-deployment') {
        await api.post(
          `${base}/deployments`,
          { previewId: preview.previewId, member: body.member, ...ack },
          key()
        );
      } else if (body.operation === 'remove-deployment') {
        await api.delete(
          `${base}/deployments/${body.deploymentId}`,
          { previewId: preview.previewId },
          key()
        );
      } else if (body.operation === 'placement-change') {
        await api.put(
          `${base}/placement`,
          { previewId: preview.previewId, placement: body.placement, ...ack },
          key()
        );
      } else {
        await api.post(
          `${base}/failover`,
          { previewId: preview.previewId, promoteLocationId: body.promoteLocationId },
          key()
        );
      }
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

/** Abort a running/baking Rollout, or retry a failed rollback. */
export function useRolloutAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { installationId: string; rolloutId: string; action: 'abort' | 'retry' }) =>
      api.post(
        `models/runtime/${args.installationId}/rollouts/${args.rolloutId}/${args.action}`,
        undefined,
        key()
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

/** Confirm or reject a pending `followLocationSet` plan. */
export function usePlanAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (args: { installationId: string; planId: string; action: 'confirm' | 'reject' }) =>
      api.post(
        `models/runtime/${args.installationId}/plans/${args.planId}/${args.action}`,
        undefined,
        key()
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: runtimeKeys.all }),
  });
}

/** The model × location matrix with per-location cost. */
export function useModelLocationMatrix() {
  return useQuery({
    queryKey: runtimeKeys.custom('matrix'),
    queryFn: async () => (await api.get<ApiResponse<RuntimeMatrix>>('models/runtime/matrix')).data,
    staleTime: 30 * 1000,
  });
}

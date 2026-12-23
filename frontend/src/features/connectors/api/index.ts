/**
 * Connector API Hooks
 *
 * CRUD hooks via createResourceHooks factory + custom action hooks.
 */

import { useEffect, useMemo, useRef } from 'react';
import {
  type UseMutationOptions,
  useInfiniteQuery,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import {
  api,
  ApiError,
  createQueryKeys,
  createResourceHooks,
  type ApiResponse,
  type ApiItemsResponse,
  type RequestOptions,
} from '@/shared/api';
import {
  DEFAULT_RECONCILE_DELAY_MS,
  insertEntityIntoLists,
  patchEntityInLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
} from '@/shared/api/optimisticListCache';
import { logger } from '@/utils/logger';
import type { HealthBand, Lifecycle } from '@/shared/types/health';
import type {
  SyncConsumerSettings,
  SyncFailure,
  SyncFailureSummary,
  SyncLogLine,
  SyncPipelineView,
  BreakerState,
  Connector,
  ConnectorFilters,
  ConnectorSetupView,
  ConnectivityTestResult,
  SetupCheckResult,
  SetupSecretMade,
  SyncMode,
  CreateConnectorInput,
  ConnectorTypeEntry,
  CreateFolderInput,
  DlqSummary,
  ExplorerBrowseParams,
  ExplorerListing,
  InvocationFilters,
  InvocationStream,
  ManagePrefixInput,
  ObjectTrace,
  PrefixFilterLists,
  RegistrationStatus,
  RollbackResponse,
  SyncHistoryEntry,
  SyncStatus,
  UpdateConnectorInput,
  UpgradeRequest,
  UpgradeResponse,
  VersionStatus,
} from '../types';
import type { AvailableBucket } from '../types';
import type { AggregateConnectorMetrics, ConnectorMetrics, MetricWindow } from '../types';
import { applyMergePatch, catalogEntryFor } from '../model/settings';
import { newIdempotencyKey } from '../model/provisioning';
import { attachmentFilename, isJsonDocument, parseSetupSecretAnswer } from '../model/setup';

// Watched sources (connectors that declare `sources`).
export * from './sources';

// Query Keys

export const connectorKeys = createQueryKeys<ConnectorFilters>('connectors');

export const connectorVersionKeys = {
  all: ['connectors', 'version'] as const,
  status: (id: string) => [...connectorVersionKeys.all, 'status', id] as const,
};

export const connectorSyncKeys = {
  all: ['connectors', 'sync'] as const,
  history: (id: string) => [...connectorSyncKeys.all, 'history', id] as const,
  job: (connectorId: string, jobId: string) =>
    [...connectorSyncKeys.all, 'job', connectorId, jobId] as const,
};

export const connectorDlqKeys = {
  all: ['connectors', 'dlq'] as const,
  summary: (id: string) => [...connectorDlqKeys.all, 'summary', id] as const,
};

/** The connector type catalog: every type this deployment can create, with its declaration. */
export const connectorCatalogKeys = {
  all: ['connectors', 'catalog'] as const,
};

// CRUD Hooks (via factory)

const hooks = createResourceHooks<
  Connector,
  CreateConnectorInput,
  UpdateConnectorInput,
  ConnectorFilters
>({
  name: 'Connector',
  basePath: 'connectors',
  keys: connectorKeys,
  keyField: 'connectorId',
  staleTime: 30 * 1000,
});

export const useConnectors = hooks.useList;
export const useConnector = hooks.useDetail;

/** A cached connector with an update applied as the server applies it. */
function withUpdate(connector: Connector, data: UpdateConnectorInput): Connector {
  const { config, tiering, ...fields } = data;
  return {
    ...connector,
    ...fields,
    ...(config
      ? { config: applyMergePatch(connector.config ?? {}, config) as Connector['config'] }
      : {}),
    // The tiering patch is partial (no availability, maybe some classes): merge it
    // over the cached settings; with none cached, the refetch brings them.
    ...(tiering && connector.tiering
      ? {
          tiering: {
            ...connector.tiering,
            ...(tiering.enabled !== undefined ? { enabled: tiering.enabled } : {}),
            classes: { ...connector.tiering.classes, ...tiering.classes },
          },
        }
      : {}),
    updatedAt: new Date().toISOString(),
  };
}

interface UpdateConnectorContext {
  previous?: Connector;
  previousLists: Array<[readonly unknown[], unknown]>;
}

/**
 * Update a connector: its name, description, status, or settings (`config`, a JSON
 * merge patch over the stored settings).
 *
 * Not the factory's `useUpdate`, whose optimistic step spreads the request over the
 * cached connector: that would REPLACE `config` with the patch, so every setting the
 * patch does not carry — the immutable ones are never sent — would vanish from the
 * detail page and the cards until the response arrived, and a cleared setting would
 * show as `null`. Here the patch is applied the way the server applies it, then the
 * server's answer replaces it.
 */
export function useUpdateConnector() {
  const queryClient = useQueryClient();

  return useMutation<
    Connector,
    ApiError,
    { id: string; data: UpdateConnectorInput },
    UpdateConnectorContext
  >({
    mutationFn: async ({ id, data }) => {
      try {
        const response = await api.patch<ApiResponse<Connector>>(`connectors/${id}`, data);
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onMutate: async ({ id, data }) => {
      await queryClient.cancelQueries({ queryKey: connectorKeys.detail(id) });
      await queryClient.cancelQueries({ queryKey: connectorKeys.lists() });
      const previous = queryClient.getQueryData<Connector>(connectorKeys.detail(id));
      const previousLists = snapshotLists(queryClient, connectorKeys.lists());
      if (previous) {
        queryClient.setQueryData<Connector>(connectorKeys.detail(id), withUpdate(previous, data));
      }
      patchEntityInLists<Connector>(
        queryClient,
        connectorKeys.lists(),
        id,
        (connector) => withUpdate(connector, data),
        'connectorId'
      );
      return { previous, previousLists };
    },
    onError: (error, { id }, context) => {
      if (context?.previous) queryClient.setQueryData(connectorKeys.detail(id), context.previous);
      restoreLists(queryClient, context?.previousLists);
      logger.error('[useUpdateConnector] Failed', {
        id,
        code: error.code,
        message: error.message,
        correlationId: error.correlationId,
      });
    },
    onSuccess: (updated, { id }) => {
      queryClient.setQueryData(connectorKeys.detail(id), updated);
      patchEntityInLists<Connector>(
        queryClient,
        connectorKeys.lists(),
        id,
        (connector) => ({ ...connector, ...updated }),
        'connectorId'
      );
      // Reconcile after the read store's projection lag, as the factory does.
      scheduleListReconcile(queryClient, connectorKeys.lists());
    },
  });
}

/** Asset disposition when a connector is deleted (mirrors DeleteConnectorRequest.mode). */
export type ConnectorDeletionMode = 'keep_assets' | 'orphan_assets' | 'archive_assets';

export interface DeleteConnectorInput {
  connectorId: string;
  /** Asset disposition — assets are always retained; mode controls linkage/visibility. */
  mode: ConnectorDeletionMode;
  /** Delete although the worker's clean-up failed. Needs `connectors:manage`. */
  force?: boolean;
}

/** What a forced delete answers: what was removed and what may remain outside the platform. */
export interface ForcedDeleteResult {
  forced: boolean;
  rowsRemoved: number;
  /** True when the rest of the connector's records are removed in the background. */
  rowsPending: boolean;
  /** What the connector's type may have left in the connected system. */
  mayRemain: { kind: string; message: string }[];
}

/**
 * Delete a connector through the backend's TWO-PHASE safeguarded contract.
 *
 * The API soft-deletes ONLY when the body carries `confirm: true` (+ a
 * disposition `mode`); a bare DELETE returns a `requiresConfirmation` preview
 * and deletes nothing. The generic factory `useDelete` sent no body, so the
 * UI toasted "deleted" while the connector stayed active — this hook is the
 * only sanctioned delete path (drive it from DeleteConnectorDialog).
 */
export function useDeleteConnector() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ connectorId, mode, force }: DeleteConnectorInput) => {
      logger.debug('[useDeleteConnector] Deleting', { connectorId, mode, force });
      const response = await api.delete<ApiResponse<Partial<ForcedDeleteResult>>>(
        `connectors/${connectorId}`,
        { confirm: true, mode, ...(force ? { force: true } : {}) }
      );
      return response.data;
    },
    onSuccess: (_data, { connectorId, force }) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
      // A forced delete shows what may remain before the page is left: the connector's own
      // read is refreshed when the dialog closes (`useRefreshConnector`).
      if (!force) queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    },
    onError: (error) => {
      logger.error('[useDeleteConnector] Failed', { error });
    },
  });
}

/** Read a connector again: for after a forced delete's result has been read. */
export function useRefreshConnector() {
  const queryClient = useQueryClient();
  return (connectorId: string) =>
    queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
}

/**
 * Create a new connector.
 *
 * Routes through the factory's `useCreate`, which optimistically inserts the
 * authoritative (POST-returned) connector into the list cache and reconciles
 * with the server after the projection SLA — so a new connector appears in the
 * list immediately instead of missing for ~1-2s while OpenSearch projects it.
 *
 * (The factory module opts out of the React Compiler via `'use no memo'`, so
 * the earlier "direct useMutation to avoid React Compiler closure issues"
 * workaround is no longer needed.)
 */
/** How far back a connector may have been created and still be this wizard's create. */
const CREATED_WINDOW_MS = 10 * 60 * 1000;

/** A failure after which the create may still have gone through on the server. */
function isUncertainCreate(error: ApiError): boolean {
  return error.status === 0 || error.status === 408 || error.status >= 500;
}

/**
 * The connector a create that went unanswered may have made: the one with this name and
 * type, created since the request was sent. `undefined` when there is none or the read
 * itself fails.
 */
async function findCreatedConnector(
  input: Pick<CreateConnectorInput, 'name' | 'connectorType'>,
  sentAt: number
): Promise<Connector | undefined> {
  try {
    const response = await api.get<ApiResponse<{ items: Connector[] } | Connector[]>>(
      'connectors',
      { suppressGlobalError: true }
    );
    const data = response.data;
    const items = Array.isArray(data) ? data : (data?.items ?? []);
    return items.find(
      (connector) =>
        connector.name === input.name &&
        connector.connectorType === input.connectorType &&
        new Date(connector.createdAt).getTime() >= sentAt - CREATED_WINDOW_MS
    );
  } catch {
    return undefined;
  }
}

/**
 * Create a connector. The API answers **202** at once with the connector in
 * `provisioning`; a worker builds it (see `model/provisioning`).
 *
 * The request always carries an `Idempotency-Key` (the wizard's, or a fresh one), so a
 * send of the same create is answered with the first answer instead of making a second
 * connector. A create is never re-sent on its own. After a timeout, a network failure or
 * a 5xx the hook reads the list instead: if the connector exists, that is the answer.
 *
 * Like the factory's `useCreate`, it inserts the returned connector into the list caches
 * at once and reconciles with the server after the projection SLA.
 */
export function useCreateConnector(
  options?: UseMutationOptions<Connector, ApiError, CreateConnectorInput>
) {
  const queryClient = useQueryClient();
  const { onSuccess: consumerOnSuccess, ...rest } = options ?? {};

  return useMutation<Connector, ApiError, CreateConnectorInput>({
    ...rest,
    mutationFn: async ({ idempotencyKey, ...body }) => {
      const sentAt = Date.now();
      try {
        const response = await api.post<ApiResponse<Connector>>('connectors', body, {
          headers: { 'Idempotency-Key': idempotencyKey ?? newIdempotencyKey() },
        });
        return response.data;
      } catch (error) {
        const apiError = ApiError.fromUnknown(error);
        if (isUncertainCreate(apiError)) {
          const existing = await findCreatedConnector(body, sentAt);
          if (existing) return existing;
        }
        throw apiError;
      }
    },
    onSuccess: async (...args) => {
      const [created] = args;
      queryClient.setQueryData(connectorKeys.detail(created.connectorId), created);
      await queryClient.cancelQueries({ queryKey: connectorKeys.lists() });
      insertEntityIntoLists<Connector, ConnectorFilters>(
        queryClient,
        connectorKeys.lists(),
        created,
        { keyField: 'connectorId' }
      );
      scheduleListReconcile(queryClient, connectorKeys.lists(), DEFAULT_RECONCILE_DELAY_MS);
      logger.info('[Connector] Created', { id: created.connectorId });
      consumerOnSuccess?.(...args);
    },
    onError: (error, variables, onMutateResult, context) => {
      logger.error('[Connector] Create failed', {
        code: error.code,
        message: error.message,
        correlationId: error.correlationId,
      });
      options?.onError?.(error, variables, onMutateResult, context);
    },
  });
}

/**
 * Retry a connector whose creation failed (`POST /connectors/{id}/provision`, 202). The
 * connector goes back to `provisioning`: the answer replaces the cached detail.
 */
export function useProvisionConnector() {
  const queryClient = useQueryClient();

  return useMutation<Connector, ApiError, string>({
    mutationFn: async (connectorId) => {
      try {
        const response = await api.post<ApiResponse<Connector>>(
          `connectors/${connectorId}/provision`
        );
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: (connector, connectorId) => {
      if (connector?.connectorId) {
        queryClient.setQueryData(connectorKeys.detail(connectorId), connector);
        patchEntityInLists<Connector>(
          queryClient,
          connectorKeys.lists(),
          connectorId,
          (cached) => ({ ...cached, ...connector }),
          'connectorId'
        );
      } else {
        void queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
      }
      void queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
    },
    onError: (error) => {
      logger.error('[useProvisionConnector] Failed', { error });
    },
  });
}

/** Every connector type this deployment can create — the wizard's provider tiles. */
export function useConnectorCatalog() {
  return useQuery({
    queryKey: connectorCatalogKeys.all,
    queryFn: async () => {
      const response =
        await api.get<ApiResponse<{ items: ConnectorTypeEntry[] }>>('connectors/catalog');
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * The catalog entry of one connector type: the newest version's declaration, which
 * labels a connector's settings on the cards and lists (the detail page reads the
 * declaration of the version the connector actually runs).
 */
export function useConnectorTypeEntry(connectorType: string | undefined) {
  const { data } = useConnectorCatalog();
  return catalogEntryFor(data, connectorType);
}

// Connectivity Test

export function useTestConnectivity() {
  return useMutation({
    mutationFn: async (connectorId: string) => {
      logger.debug('[useTestConnectivity] Testing', { connectorId });
      const response = await api.post<ApiResponse<ConnectivityTestResult>>(
        `connectors/${connectorId}/test`
      );
      return response.data;
    },
    onError: (error) => {
      logger.error('[useTestConnectivity] Failed', { error });
    },
  });
}

// Sync Operations

const TERMINAL_SYNC_STATUSES = new Set<string>(['completed', 'failed', 'cancelled']);

/** A sync in this state will not change again. */
export function isTerminalSyncStatus(status: string | undefined): boolean {
  return !!status && TERMINAL_SYNC_STATUSES.has(status);
}

/** Poll interval for sync history / job status while a sync is in flight. */
export const SYNC_ACTIVE_POLL_MS = 3 * 1000;

export interface TriggerSyncInput {
  connectorId: string;
  /** `copy` (the default) copies what the catalog lacks; `count` only lists and reports totals. */
  mode?: SyncMode;
}

export function useTriggerSync() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ connectorId, mode = 'copy' }: TriggerSyncInput) => {
      logger.debug('[useTriggerSync] Triggering', { connectorId, mode });
      const response = await api.post<ApiResponse<{ syncId: string; mode?: SyncMode }>>(
        `connectors/${connectorId}/sync`,
        { mode }
      );
      return response.data;
    },
    onSuccess: (_data, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
      queryClient.invalidateQueries({ queryKey: connectorSyncKeys.history(connectorId) });
    },
    onError: (error) => {
      logger.error('[useTriggerSync] Failed', { error });
    },
  });
}

// Setup (a type that declares `setup`: the customer deploys their side, then Check connection)

export const connectorSetupKeys = {
  all: ['connectors', 'setup'] as const,
  view: (id: string) => [...connectorSetupKeys.all, 'view', id] as const,
};

/**
 * The steps and values the customer needs. Not retried: a 409 (`SETUP_UNAVAILABLE`,
 * `SETUP_NOT_SUPPORTED`, `CONNECTOR_PROVISIONING`) is an answer, not a blip. An empty
 * id leaves the query off.
 */
export function useConnectorSetup(connectorId: string) {
  return useQuery<ConnectorSetupView, ApiError>({
    queryKey: connectorSetupKeys.view(connectorId),
    queryFn: async () => {
      try {
        const response = await api.get<ApiResponse<ConnectorSetupView>>(
          `connectors/${connectorId}/setup`
        );
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    enabled: !!connectorId,
    retry: false,
    staleTime: 0,
  });
}

/**
 * Check the customer's side. A pass on an `awaiting_setup` connector activates it on the
 * server, so the connector and the lists are read again whatever the answer says.
 */
export function useCheckConnectorSetup() {
  const queryClient = useQueryClient();

  return useMutation<SetupCheckResult, ApiError, string>({
    mutationFn: async (connectorId) => {
      try {
        const response = await api.post<ApiResponse<SetupCheckResult>>(
          `connectors/${connectorId}/setup/check`
        );
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: (result, connectorId) => {
      if (result.passed) {
        void queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
        void queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
        void queryClient.invalidateQueries({ queryKey: connectorSetupKeys.view(connectorId) });
      }
    },
    onError: (error) => {
      logger.error('[useCheckConnectorSetup] Failed', { code: error.code, status: error.status });
    },
  });
}

/** What a template download did: the name the file was saved under. Never its content. */
export interface SetupTemplateSaved {
  filename: string;
}

/** Hand the browser a file to save, from memory; nothing is kept after the click. */
function saveAsFile(text: string, filename: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.rel = 'noopener';
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  link.remove();
  // Revoked after the click has been handled, so the save is not cut short.
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/**
 * Download the filled-in template of a `file` setup (`GET connectors/{id}/setup/template`,
 * offered when the view says `template.download: true`). The answer's body IS the
 * template, a JSON document with no envelope; it is saved as served, under the name its
 * `Content-Disposition` gives (`medialake-setup.json` when it gives none).
 *
 * The body is never cached or logged: the read asks the browser not to store it, it is
 * saved inside the request and dropped, and the mutation's result holds only the file name.
 */
export function useDownloadSetupTemplate() {
  return useMutation<SetupTemplateSaved, ApiError, string>({
    mutationFn: async (connectorId) => {
      // The refusal (409 SETUP_UNAVAILABLE) is shown by the panel, not the global handler.
      const options: RequestOptions = { cache: 'no-store', suppressGlobalError: true };
      let text: string;
      let disposition: string | null;
      try {
        const response = await api.raw().get(`connectors/${connectorId}/setup/template`, options);
        disposition = response.headers.get('Content-Disposition');
        text = await response.text();
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
      if (!isJsonDocument(text)) {
        throw ApiError.fromUnknown(new Error('The template answer is not a JSON document'));
      }
      const filename = attachmentFilename(disposition);
      saveAsFile(text, filename);
      return { filename };
    },
    // Code and status only: never the body.
    onError: (error) => {
      logger.error('[useDownloadSetupTemplate] Failed', { code: error.code, status: error.status });
    },
  });
}

/** What "Make a new key" is asked with. */
export interface MakeSetupSecretInput {
  connectorId: string;
  /** A name in the setup view's `secrets`. */
  name: string;
  /**
   * Receives the new key. This is the only way the key leaves the request: the mutation's
   * own result holds the name alone, so no cache, devtools or global handler sees the key.
   */
  onMade: (made: SetupSecretMade) => void;
}

/** The mutation's result: never the key. */
export interface SetupSecretAsked {
  name: string;
}

/**
 * Make a NEW setup key (`POST connectors/{id}/setup/secret` with `{name}`). The answer is
 * `{name, value, previousValidUntil}`; a stored key is never read back.
 *
 * The key is a secret shown once, so: it is handed to `onMade` and not returned (the
 * mutation cache keeps only the name); the request asks the browser not to store the
 * answer; there is no retry (a second request would make a second key and end the grace
 * of the one before); a finished mutation is dropped at once; errors are logged by code and
 * status only, and refusals are shown by the panel, not the global handler.
 */
export function useMakeSetupSecret() {
  return useMutation<SetupSecretAsked, ApiError, MakeSetupSecretInput>({
    mutationFn: async ({ connectorId, name, onMade }) => {
      const options: RequestOptions = { cache: 'no-store', suppressGlobalError: true };
      let body: unknown;
      try {
        const response = await api.post<ApiResponse<unknown>>(
          `connectors/${connectorId}/setup/secret`,
          { name },
          options
        );
        body = response?.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
      const made = parseSetupSecretAnswer(body, name);
      if (!made) {
        // The answer is not named: it may hold the key.
        throw ApiError.fromUnknown(new Error('The new key answer is not in the expected shape'));
      }
      onMade(made);
      return { name: made.name };
    },
    retry: false,
    gcTime: 0,
    onError: (error) => {
      logger.error('[useMakeSetupSecret] Failed', { code: error.code, status: error.status });
    },
  });
}

export function useSyncHistory(connectorId: string) {
  return useQuery({
    queryKey: connectorSyncKeys.history(connectorId),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<SyncHistoryEntry>>(
        `connectors/${connectorId}/sync`
      );
      return response.data.items;
    },
    enabled: !!connectorId,
    staleTime: 30 * 1000,
    // Keep the table live while a sync row is in flight; stop once every row is terminal.
    refetchInterval: (query) =>
      query.state.data?.some((entry) => !isTerminalSyncStatus(entry.status))
        ? SYNC_ACTIVE_POLL_MS
        : false,
  });
}

// DLQ Summary

export function useDlqSummary(connectorId: string) {
  return useQuery({
    queryKey: connectorDlqKeys.summary(connectorId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<DlqSummary>>(
        `connectors/${connectorId}/dlq/summary`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 30 * 1000,
    refetchInterval: 30 * 1000,
  });
}

// Version Management

export function useConnectorVersionStatus(connectorId: string) {
  return useQuery({
    queryKey: connectorVersionKeys.status(connectorId),
    queryFn: async () => {
      logger.debug('[useConnectorVersionStatus] Fetching', { connectorId });
      const response = await api.get<ApiResponse<VersionStatus>>(
        `connectors/${connectorId}/version-status`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 30 * 1000,
  });
}

/**
 * Version status for several connectors at once (one cached query each, shared with
 * {@link useConnectorVersionStatus}). Returns the ids that can be upgraded; a connector
 * whose status has not loaded, or failed to load, is not counted as upgradable.
 */
export function useUpgradableConnectorIds(connectorIds: string[]): Set<string> {
  const results = useQueries({
    queries: connectorIds.map((connectorId) => ({
      queryKey: connectorVersionKeys.status(connectorId),
      queryFn: async () => {
        const response = await api.get<ApiResponse<VersionStatus>>(
          `connectors/${connectorId}/version-status`
        );
        return response.data;
      },
      staleTime: 30 * 1000,
    })),
  });
  // The results array is new on every render; key the memo on what it says instead.
  const upgradable = results.map((r) => (r.data?.canUpgrade ? '1' : '0')).join('');
  return useMemo(
    () => new Set(connectorIds.filter((_, index) => upgradable[index] === '1')),
    [connectorIds, upgradable]
  );
}

export function useUpgradeConnector() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      connectorId,
      targetVersion,
    }: {
      connectorId: string;
      targetVersion?: string;
    }) => {
      logger.debug('[useUpgradeConnector] Upgrading', { connectorId, targetVersion });
      const body: UpgradeRequest = targetVersion ? { targetVersion } : {};
      const response = await api.post<ApiResponse<UpgradeResponse>>(
        `connectors/${connectorId}/upgrade`,
        body
      );
      return response.data;
    },
    onSuccess: (data) => {
      logger.info('[useUpgradeConnector] Success', { connectorId: data.connectorId });
      queryClient.invalidateQueries({ queryKey: connectorVersionKeys.status(data.connectorId) });
      queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
    },
    onError: (error) => {
      logger.error('[useUpgradeConnector] Failed', { error });
    },
  });
}

export function useRollbackConnector() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ connectorId }: { connectorId: string }) => {
      logger.debug('[useRollbackConnector] Rolling back', { connectorId });
      const response = await api.post<ApiResponse<RollbackResponse>>(
        `connectors/${connectorId}/rollback`
      );
      return response.data;
    },
    onSuccess: (data) => {
      logger.info('[useRollbackConnector] Success', { connectorId: data.connectorId });
      queryClient.invalidateQueries({ queryKey: connectorVersionKeys.status(data.connectorId) });
      queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
    },
    onError: (error) => {
      logger.error('[useRollbackConnector] Failed', { error });
    },
  });
}

// Available Buckets

export function useAvailableBuckets() {
  return useQuery({
    queryKey: [...connectorKeys.all, 'available-buckets'] as const,
    queryFn: async () => {
      logger.debug('[useAvailableBuckets] Fetching');
      const response = await api.get<ApiItemsResponse<AvailableBucket>>(
        'connectors/available-buckets'
      );
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000, // 5 minutes cache
  });
}

// Enable / Disable (pause / resume ingest)

export function useEnableConnector() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (connectorId: string) => {
      logger.debug('[useEnableConnector] Enabling', { connectorId });
      const response = await api.post<ApiResponse<{ status: string }>>(
        `connectors/${connectorId}/enable`
      );
      return response.data;
    },
    onSuccess: (_data, connectorId) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
      queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
    },
    onError: (error) => {
      logger.error('[useEnableConnector] Failed', { error });
    },
  });
}

export function useDisableConnector() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (connectorId: string) => {
      logger.debug('[useDisableConnector] Disabling', { connectorId });
      const response = await api.post<ApiResponse<{ status: string }>>(
        `connectors/${connectorId}/disable`
      );
      return response.data;
    },
    onSuccess: (_data, connectorId) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
      queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
    },
    onError: (error) => {
      logger.error('[useDisableConnector] Failed', { error });
    },
  });
}

// Store webhook (webhook ingest mode)

/**
 * Ask again for a connector's store webhook after its activation failed. Answers `202`
 * with the connector (`webhook.state` `activating`), which replaces the cached detail.
 */
export function useActivateConnectorWebhook() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (connectorId: string) => {
      logger.debug('[useActivateConnectorWebhook] Activating', { connectorId });
      const response = await api.post<ApiResponse<Connector>>(
        `connectors/${connectorId}/webhook/activate`
      );
      return response.data;
    },
    onSuccess: (data, connectorId) => {
      if (data) queryClient.setQueryData(connectorKeys.detail(connectorId), data);
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    },
    onError: (error) => {
      logger.error('[useActivateConnectorWebhook] Failed', { error });
    },
  });
}

/** Rotate the store webhook's key now. The worker runs it; the key is never returned. */
export function useRotateConnectorWebhookKey() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (connectorId: string) => {
      logger.debug('[useRotateConnectorWebhookKey] Rotating', { connectorId });
      const response = await api.post<ApiResponse<{ connectorId: string; rotation: string }>>(
        `connectors/${connectorId}/webhook/rotate`
      );
      return response.data;
    },
    onSuccess: (_data, connectorId) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    },
    onError: (error) => {
      logger.error('[useRotateConnectorWebhookKey] Failed', { error });
    },
  });
}

// External ID Rotation

export function useRotateExternalId() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (connectorId: string) => {
      logger.debug('[useRotateExternalId] Rotating', { connectorId });
      const response = await api.post<ApiResponse<{ newExternalId: string }>>(
        `connectors/${connectorId}/rotate-external-id`
      );
      return response.data;
    },
    onSuccess: (_data, connectorId) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    },
    onError: (error) => {
      logger.error('[useRotateExternalId] Failed', { error });
    },
  });
}

// Sync Job Status

export interface SyncJobStatus {
  jobId: string;
  connectorId: string;
  status: SyncStatus;
  statusMessage?: string;
  progressPct: number;
  stats: Record<string, number>;
  createdAt: string;
  updatedAt?: string;
}

export function useSyncJobStatus(connectorId: string, jobId: string) {
  return useQuery({
    queryKey: connectorSyncKeys.job(connectorId, jobId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<SyncJobStatus>>(
        `connectors/${connectorId}/sync/${jobId}`
      );
      return response.data;
    },
    enabled: !!connectorId && !!jobId,
    // Poll until the job is terminal. A job with no data yet (first read, or a failed read)
    // and a `pending` job keep polling too: stopping there froze the UI on a running sync.
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (isTerminalSyncStatus(status)) return false;
      if (status === 'discovering') return 10 * 1000;
      return SYNC_ACTIVE_POLL_MS;
    },
  });
}

/**
 * Follow the connector's active sync job wherever the detail page is open (not only in
 * the Sync History tab) and, once it reaches a terminal state, refresh the connector
 * (header badge, `activeSyncJobId`) and the sync history so they show the final result.
 * `onTerminal` runs once per job.
 */
export function useActiveSyncJob(
  connectorId: string,
  jobId: string,
  onTerminal?: (status: SyncJobStatus['status']) => void
) {
  const queryClient = useQueryClient();
  const query = useSyncJobStatus(connectorId, jobId);
  const status = query.data?.status;
  const handledJobRef = useRef<string | null>(null);

  useEffect(() => {
    if (!jobId || !status || !isTerminalSyncStatus(status)) return;
    if (handledJobRef.current === jobId) return;
    handledJobRef.current = jobId;
    void queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    void queryClient.invalidateQueries({ queryKey: connectorSyncKeys.history(connectorId) });
    onTerminal?.(status);
  }, [connectorId, jobId, status, queryClient, onTerminal]);

  return query;
}

export function useCancelSync() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ connectorId, jobId }: { connectorId: string; jobId: string }) => {
      logger.debug('[useCancelSync] Cancelling', { connectorId, jobId });
      const response = await api.post<ApiResponse<{ status: string }>>(
        `connectors/${connectorId}/sync/${jobId}/cancel`
      );
      return response.data;
    },
    onSuccess: (_data, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorSyncKeys.history(connectorId) });
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    },
    onError: (error) => {
      logger.error('[useCancelSync] Failed', { error });
    },
  });
}

// Connector Health

export interface ConnectorQueueDepth {
  queueName: string;
  kind: 'hooks_dlq' | 'function_dlq';
  depth: number | null;
}

interface ConnectorHealth {
  connectorId: string;
  band: HealthBand;
  /** Orthogonal "is this supposed to be running" axis (paused, syncing, ...). */
  lifecycle: Lifecycle;
  connectorStatus: string;
  metrics: Record<string, number>;
  issues: Array<{ type: string; message: string; band?: string }>;
  /**
   * Each dead-letter queue the connector has beyond the platform's own (its hooks queue's and
   * each worker function's). `depth` is `null` when the queue could not be read. Absent from
   * an older answer.
   */
  queues?: ConnectorQueueDepth[];
  /** Asset Service circuit-breaker state. */
  breaker?: BreakerState;
  lastHealthCheck?: string;
  lastSuccessfulIngest?: string;
}

export function useConnectorHealth(connectorId: string) {
  return useQuery({
    queryKey: [...connectorKeys.all, 'health', connectorId] as const,
    queryFn: async () => {
      const response = await api.get<ApiResponse<ConnectorHealth>>(
        `connectors/${connectorId}/health`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 30 * 1000,
    // Reflect a health transition within the provisional <=30s refresh window.
    refetchInterval: 30 * 1000,
  });
}

// Metrics (CloudWatch time-series)

export const connectorMetricsKeys = {
  all: ['connectors', 'metrics'] as const,
  aggregate: (window: MetricWindow) => [...connectorMetricsKeys.all, 'aggregate', window] as const,
  detail: (id: string, window: MetricWindow) =>
    [...connectorMetricsKeys.all, 'detail', id, window] as const,
};

/**
 * Aggregate connector metrics across the tenant, plus a per-connector breakdown.
 *
 * One call hydrates the monitoring dashboard's aggregate chart AND every
 * per-connector sparkline, so a tenant with many connectors does not trigger
 * one backend request per card.
 */
export function useConnectorsMetrics(window: MetricWindow = '24h') {
  return useQuery({
    queryKey: connectorMetricsKeys.aggregate(window),
    queryFn: async () => {
      const response = await api.get<ApiResponse<AggregateConnectorMetrics>>(
        `connectors/metrics/summary?window=${window}`
      );
      return response.data;
    },
    staleTime: 30 * 1000,
    refetchInterval: 60 * 1000,
  });
}

/** Time-series metrics for a single connector (SQS + Lambda). */
export function useConnectorMetrics(connectorId: string, window: MetricWindow = '24h') {
  return useQuery({
    queryKey: connectorMetricsKeys.detail(connectorId, window),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ConnectorMetrics>>(
        `connectors/${connectorId}/metrics?window=${window}`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 30 * 1000,
    refetchInterval: 60 * 1000,
  });
}

// Debug Console

export const connectorDebugKeys = {
  all: ['connectors', 'debug'] as const,
  trace: (id: string, storageUri: string) =>
    [...connectorDebugKeys.all, 'trace', id, storageUri] as const,
  invocations: (id: string, filters: InvocationFilters) =>
    [...connectorDebugKeys.all, 'invocations', id, filters] as const,
};

/** Single-object ingestion trace. Only runs when a storageUri is provided. */
export function useObjectTrace(connectorId: string, storageUri: string) {
  return useQuery({
    queryKey: connectorDebugKeys.trace(connectorId, storageUri),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ObjectTrace>>(
        `connectors/${connectorId}/debug/trace?storageUri=${encodeURIComponent(storageUri)}`
      );
      return response.data;
    },
    enabled: !!connectorId && !!storageUri,
    staleTime: 15 * 1000,
  });
}

/** Recent Worker invocations — failure-first, filterable. */
export function useInvocations(connectorId: string, filters: InvocationFilters = {}) {
  return useQuery({
    queryKey: connectorDebugKeys.invocations(connectorId, filters),
    queryFn: async () => {
      const params = new URLSearchParams();
      if (filters.window) params.set('window', filters.window);
      if (filters.outcome) params.set('outcome', filters.outcome);
      if (filters.origin) params.set('origin', filters.origin);
      if (filters.errorClass) params.set('errorClass', filters.errorClass);
      if (filters.q) params.set('q', filters.q);
      if (filters.limit) params.set('limit', String(filters.limit));
      const qs = params.toString();
      const response = await api.get<ApiResponse<InvocationStream>>(
        `connectors/${connectorId}/debug/invocations${qs ? `?${qs}` : ''}`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 15 * 1000,
    refetchInterval: 30 * 1000,
  });
}

/** Read the Asset Service breaker state off the health endpoint. */
export function useBreakerState(connectorId: string): BreakerState | undefined {
  const { data } = useConnectorHealth(connectorId);
  return data?.breaker;
}

// S3 Explorer

export const connectorExplorerKeys = {
  all: ['connectors', 'explorer'] as const,
  browse: (id: string, params: ExplorerBrowseParams) =>
    [...connectorExplorerKeys.all, 'browse', id, params] as const,
  // Distinct from `browse`: an infinite query caches `{ pages, pageParams }`, and one
  // key holds one value, so sharing it with the plain query corrupts whichever
  // mounts second. Still under the `browse` prefix for invalidation.
  browseInfinite: (id: string, params: ExplorerBrowseParams) =>
    [...connectorExplorerKeys.all, 'browse', id, params, 'infinite'] as const,
  registration: (id: string, storageUri: string) =>
    [...connectorExplorerKeys.all, 'registration', id, storageUri] as const,
};

/** Browse a connected bucket: folders (prefix tree) + objects, lazily paginated. */
export function useExplorerObjects(connectorId: string, params: ExplorerBrowseParams = {}) {
  return useQuery({
    queryKey: connectorExplorerKeys.browse(connectorId, params),
    queryFn: async () => {
      const qs = new URLSearchParams();
      if (params.prefix) qs.set('prefix', params.prefix);
      if (params.token) qs.set('token', params.token);
      if (params.search) qs.set('search', params.search);
      if (params.mode) qs.set('mode', params.mode);
      const suffix = qs.toString();
      const response = await api.get<ApiResponse<ExplorerListing>>(
        `connectors/${connectorId}/explorer/objects${suffix ? `?${suffix}` : ''}`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 30 * 1000,
  });
}

/**
 * Lazily-paginated browse for the Explorer — one prefix page at a time, never the whole bucket
 * Load-more accumulation is handled by TanStack's infinite-query cache.
 */
export function useExplorerObjectsInfinite(
  connectorId: string,
  params: Omit<ExplorerBrowseParams, 'token'> = {}
) {
  return useInfiniteQuery({
    queryKey: connectorExplorerKeys.browseInfinite(connectorId, params),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      const qs = new URLSearchParams();
      if (params.prefix) qs.set('prefix', params.prefix);
      if (params.search) qs.set('search', params.search);
      if (params.mode) qs.set('mode', params.mode);
      if (pageParam) qs.set('token', pageParam);
      const suffix = qs.toString();
      const response = await api.get<ApiResponse<ExplorerListing>>(
        `connectors/${connectorId}/explorer/objects${suffix ? `?${suffix}` : ''}`
      );
      return response.data;
    },
    getNextPageParam: (lastPage) =>
      lastPage.hasMore ? (lastPage.nextToken ?? undefined) : undefined,
    enabled: !!connectorId,
    staleTime: 30 * 1000,
  });
}

/** Lazily resolve one object's inline registration status. */
export function useRegistrationStatus(connectorId: string, storageUri: string, enabled = true) {
  return useQuery({
    queryKey: connectorExplorerKeys.registration(connectorId, storageUri),
    queryFn: async () => {
      const response = await api.get<ApiResponse<RegistrationStatus>>(
        `connectors/${connectorId}/explorer/registration?storageUri=${encodeURIComponent(storageUri)}`
      );
      return response.data;
    },
    enabled: !!connectorId && !!storageUri && enabled,
    staleTime: 60 * 1000,
  });
}

/** Add/remove a pattern on the connector's key filter, `include` or `exclude`. */
export function useManagePrefix() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ connectorId, action, prefix, list }: ManagePrefixInput) => {
      const response = await api.patch<ApiResponse<{ prefixFilter: PrefixFilterLists }>>(
        `connectors/${connectorId}/explorer/prefixes`,
        { action, prefix, list: list ?? 'include' }
      );
      return response.data;
    },
    onSuccess: (_data, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
    },
    onError: (error) => {
      logger.error('[useManagePrefix] Failed', { error });
    },
  });
}

/** Create a folder (zero-byte placeholder) in the bucket (read-write). */
export function useCreateFolder() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ connectorId, prefix }: CreateFolderInput) => {
      const response = await api.post<ApiResponse<{ prefix: string; created: boolean }>>(
        `connectors/${connectorId}/explorer/folders`,
        { prefix }
      );
      return response.data;
    },
    onSuccess: (_data, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorExplorerKeys.all });
      logger.debug('[useCreateFolder] Created', { connectorId });
    },
    onError: (error) => {
      logger.error('[useCreateFolder] Failed', { error });
    },
  });
}

// Sync live view (Sync History)

/** One sync, stage by stage. Polls every 5 s while it runs, stops when it finishes. */
export function useSyncPipeline(connectorId: string, jobId: string) {
  return useQuery({
    queryKey: [...connectorSyncKeys.all, 'pipeline', connectorId, jobId] as const,
    queryFn: async () => {
      const response = await api.get<ApiResponse<SyncPipelineView>>(
        `connectors/${connectorId}/sync/${jobId}/pipeline`
      );
      return response.data;
    },
    enabled: !!connectorId && !!jobId,
    refetchInterval: (query) => (query.state.data?.live === false ? false : 5000),
  });
}

/** Recent log lines of a running sync; nothing is fetched once it has finished. */
export function useSyncLogs(connectorId: string, jobId: string, live: boolean) {
  return useQuery({
    queryKey: [...connectorSyncKeys.all, 'logs', connectorId, jobId] as const,
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ available: boolean; lines: SyncLogLine[] }>>(
        `connectors/${connectorId}/sync/${jobId}/logs`
      );
      return response.data;
    },
    enabled: !!connectorId && !!jobId && live,
    refetchInterval: live ? 10000 : false,
  });
}

/** Change the shared sync consumer's pace (platform operators). */
export function useUpdateSyncConsumer() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (change: Partial<SyncConsumerSettings>) => {
      const response = await api.put<ApiResponse<SyncConsumerSettings>>(
        'connectors/sync-consumer',
        change
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: [...connectorSyncKeys.all, 'pipeline'] });
    },
    onError: (error) => {
      logger.error('[useUpdateSyncConsumer] Failed', { error });
    },
  });
}

/** A sync's failed objects (first page; the panel shows up to 200). */
export function useSyncFailures(connectorId: string, jobId: string, enabled: boolean) {
  return useQuery({
    queryKey: [...connectorSyncKeys.all, 'failures', connectorId, jobId] as const,
    queryFn: async () => {
      const response = await api.get<
        ApiResponse<{ items: SyncFailure[]; nextCursor: string | null }>
      >(`connectors/${connectorId}/sync/${jobId}/failures?limit=200`);
      return response.data;
    },
    enabled: !!connectorId && !!jobId && enabled,
    refetchInterval: 10000,
  });
}

/**
 * Counts of a sync's failed objects and its current background retry run. When the
 * count changes (a retry recovered objects), the sync's progress line and its
 * history row are refreshed too: neither polls once the sync has finished.
 */
export function useSyncFailureSummary(connectorId: string, jobId: string, enabled: boolean) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: [...connectorSyncKeys.all, 'failures', connectorId, jobId, 'summary'] as const,
    queryFn: async () => {
      const response = await api.get<ApiResponse<SyncFailureSummary>>(
        `connectors/${connectorId}/sync/${jobId}/failures/summary`
      );
      return response.data;
    },
    enabled: !!connectorId && !!jobId && enabled,
    refetchInterval: (query) => (query.state.data?.run?.status === 'running' ? 5000 : 15000),
  });
  const total = query.data?.total;
  const seen = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (total === undefined) return;
    if (seen.current !== undefined && seen.current !== total) {
      queryClient.invalidateQueries({
        queryKey: [...connectorSyncKeys.all, 'pipeline', connectorId, jobId],
      });
      queryClient.invalidateQueries({ queryKey: connectorSyncKeys.history(connectorId) });
    }
    seen.current = total;
  }, [total, connectorId, jobId, queryClient]);
  return query;
}

/**
 * Retry a sync's failed objects: the keys given (in the request), or every failed
 * object matching an optional reason and key prefix (a background run).
 */
export function useRetrySyncFailures(connectorId: string, jobId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (target: { keys: string[] } | { reason?: string; prefix?: string } = {}) => {
      const response = await api.post<
        ApiResponse<{ queued?: number; more?: boolean; background?: boolean; runId?: string }>
      >(`connectors/${connectorId}/sync/${jobId}/failures/retry`, target);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: [...connectorSyncKeys.all, 'failures', connectorId, jobId],
      });
      queryClient.invalidateQueries({
        queryKey: [...connectorSyncKeys.all, 'pipeline', connectorId, jobId],
      });
    },
    onError: (error) => logger.error('[useRetrySyncFailures] Failed', { error }),
  });
}

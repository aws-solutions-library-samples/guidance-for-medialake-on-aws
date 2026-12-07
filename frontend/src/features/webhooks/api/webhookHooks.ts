/**
 * Webhooks API hooks — React Query wrappers over `/webhooks` (management API).
 *
 * Generated secrets come back once, on the create / rotate / update response
 * (`revealedSecrets`). Callers surface them immediately and never cache them: the
 * mutation results are not written into the query cache.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type {
  CreateWebhookEndpointInput,
  UpdateWebhookEndpointInput,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookSettings,
  WebhookTestResult,
} from '../types';

interface Page<T> {
  items: T[];
  nextCursor: string | null;
}

export interface WebhookEndpointFilters {
  kind?: string;
  pipelineId?: string;
  triggerInstanceId?: string;
}

export const webhookKeys = {
  all: ['webhooks'] as const,
  lists: () => [...webhookKeys.all, 'list'] as const,
  list: (filters: WebhookEndpointFilters) => [...webhookKeys.lists(), filters] as const,
  detail: (id: string) => [...webhookKeys.all, 'detail', id] as const,
  deliveries: (id: string) => [...webhookKeys.all, 'deliveries', id] as const,
  settings: () => [...webhookKeys.all, 'settings'] as const,
};

function query(filters: WebhookEndpointFilters): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value) params.set(key, value);
  }
  const qs = params.toString();
  return qs ? `webhooks?${qs}` : 'webhooks';
}

/** Strip the one-time values so they can never land in the cache. */
function withoutSecrets(endpoint: WebhookEndpoint): WebhookEndpoint {
  const copy = { ...endpoint };
  delete copy.revealedSecrets;
  return copy;
}

export function useWebhookEndpoints(
  filters: WebhookEndpointFilters = {},
  options: { enabled?: boolean } = {}
) {
  return useQuery({
    queryKey: webhookKeys.list(filters),
    queryFn: async () =>
      (await api.get<ApiResponse<Page<WebhookEndpoint>>>(query(filters))).data.items,
    staleTime: 15_000,
    enabled: options.enabled ?? true,
  });
}

export function useWebhookEndpoint(endpointId: string | undefined) {
  return useQuery({
    queryKey: webhookKeys.detail(endpointId ?? ''),
    queryFn: async () =>
      (await api.get<ApiResponse<WebhookEndpoint>>(`webhooks/${endpointId}`)).data,
    enabled: Boolean(endpointId),
    staleTime: 15_000,
  });
}

function useInvalidate() {
  const queryClient = useQueryClient();
  return (endpointId?: string) => {
    void queryClient.invalidateQueries({ queryKey: webhookKeys.lists() });
    if (endpointId) {
      void queryClient.invalidateQueries({ queryKey: webhookKeys.detail(endpointId) });
    }
  };
}

export function useCreateWebhookEndpoint() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async (input: CreateWebhookEndpointInput) =>
      (await api.post<ApiResponse<WebhookEndpoint>>('webhooks', input)).data,
    onSuccess: (endpoint) => invalidate(endpoint.endpointId),
  });
}

export function useUpdateWebhookEndpoint(endpointId: string) {
  const queryClient = useQueryClient();
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async (input: UpdateWebhookEndpointInput) =>
      (await api.patch<ApiResponse<WebhookEndpoint>>(`webhooks/${endpointId}`, input)).data,
    onSuccess: (endpoint) => {
      queryClient.setQueryData(webhookKeys.detail(endpointId), withoutSecrets(endpoint));
      invalidate(endpointId);
    },
  });
}

export function useRevokeWebhookEndpoint() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: async (endpointId: string) => {
      await api.delete(`webhooks/${endpointId}`);
      return endpointId;
    },
    onSuccess: (endpointId) => invalidate(endpointId),
  });
}

export function useRotateWebhookSecret(endpointId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: { ref: string; graceSeconds: number; value?: string }) =>
      (await api.post<ApiResponse<WebhookEndpoint>>(`webhooks/${endpointId}/rotate`, input)).data,
    onSuccess: (endpoint) => {
      queryClient.setQueryData(webhookKeys.detail(endpointId), withoutSecrets(endpoint));
    },
  });
}

export function useTestWebhookEndpoint(endpointId: string) {
  return useMutation({
    mutationFn: async (input: {
      headers: Record<string, string>;
      body: string;
      skipAuth?: boolean;
    }) =>
      (await api.post<ApiResponse<WebhookTestResult>>(`webhooks/${endpointId}/test`, input)).data,
  });
}

export function useWebhookDeliveries(endpointId: string | undefined) {
  return useQuery({
    queryKey: webhookKeys.deliveries(endpointId ?? ''),
    queryFn: async () =>
      (
        await api.get<ApiResponse<Page<WebhookDelivery>>>(
          `webhooks/${endpointId}/deliveries?limit=25`
        )
      ).data.items,
    enabled: Boolean(endpointId),
    refetchInterval: 15_000,
  });
}

export function useReplayWebhookDelivery(endpointId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (deliveryId: string) =>
      (
        await api.post<ApiResponse<{ deliveryId: string; executionId?: string }>>(
          `webhooks/${endpointId}/deliveries/${deliveryId}/replay`
        )
      ).data,
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: webhookKeys.deliveries(endpointId) }),
  });
}

export function useWebhookSettings(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: webhookKeys.settings(),
    queryFn: async () => (await api.get<ApiResponse<WebhookSettings>>('webhooks/settings')).data,
    enabled: options.enabled ?? true,
  });
}

/**
 * Which verifier types this tenant may use, for disabling choices up front.
 *
 * Needs `webhooks.settings:read`; without it the list is `null` and every choice is
 * offered (the server still refuses a forbidden one — this only spares the user the
 * round trip). URL-only is removed unless the tenant has opted in: the platform
 * ceiling is enforced server-side as well.
 */
export function useAllowedVerifiers(canReadSettings: boolean): readonly string[] | null {
  const { data } = useWebhookSettings({ enabled: canReadSettings });
  if (!canReadSettings || !data) return null;
  const base = data.allowedVerifiers ?? ALL_VERIFIER_TYPES;
  return data.allowUrlSecretAuth ? base : base.filter((v) => v !== 'url_secret');
}

const ALL_VERIFIER_TYPES: readonly string[] = [
  'hmac',
  'standard_webhooks',
  'bearer',
  'jwt',
  'ip_allowlist',
  'url_secret',
  'jira',
  'github',
  'twelvelabs',
  'fal',
];

export function useUpdateWebhookSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: WebhookSettings) =>
      (await api.put<ApiResponse<WebhookSettings>>('webhooks/settings', input)).data,
    onSuccess: (settings) => queryClient.setQueryData(webhookKeys.settings(), settings),
  });
}

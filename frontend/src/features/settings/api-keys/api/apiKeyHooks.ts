/**
 * API Key hooks.
 *
 * Thin React Query wrappers over the auth API-key endpoints:
 *   - useApiKeys()            GET    /auth/api-keys        (list)
 *   - useApiKey(keyId)        GET    /auth/api-keys/{id}   (single)
 *   - useCreateApiKey()       POST   /auth/api-keys        (one-time secret)
 *   - useRevokeApiKey()       DELETE /auth/api-keys/{id}   (revoke)
 *   - useRotateApiKey()       POST   /auth/api-keys/{id}/rotate (new one-time secret)
 *
 * The plaintext `apiKey` returned by create/rotate is shown exactly once and is
 * never retrievable again, so callers surface it immediately and never cache it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiItemsResponse, ApiResponse, ResponseMeta } from '@/shared/api';

export type ApiKeyStatus = 'active' | 'expired' | 'revoked';

export interface ApiKeyRateLimit {
  /** Requests allowed per window */
  requestsPerMinute?: number;
  /** Burst allowance */
  burst?: number;
}

export interface ApiKey {
  keyId: string;
  name: string;
  keyPrefix: string;
  status: ApiKeyStatus;
  expiresAt: string | null;
  allowedActions: string[];
  allowedResources: string[];
  allowedIps: string[];
  rateLimit: ApiKeyRateLimit | null;
  createdAt?: string | null;
}

export interface CreateApiKeyInput {
  name: string;
  expiresAt: string;
  allowedActions: string[];
  allowedResources?: string[];
  allowedIps?: string[];
  rateLimit?: ApiKeyRateLimit;
}

export interface RotateApiKeyInput {
  keyId: string;
  graceHours?: number;
}

/**
 * Result of a create/rotate call: the entity plus the one-time plaintext secret
 * and the server warning explaining it will not be shown again.
 */
export interface ApiKeySecretResult {
  key: ApiKey;
  /** One-time plaintext secret, returned exactly once. */
  apiKey: string;
  /** Server warning about the one-time nature of the secret. */
  warning?: string;
}

const apiKeyKeys = {
  all: ['api-keys'] as const,
  detail: (keyId: string) => ['api-keys', keyId] as const,
};

export function useApiKeys() {
  return useQuery({
    queryKey: apiKeyKeys.all,
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<ApiKey>>('auth/api-keys');
      return response.data.items;
    },
  });
}

export function useApiKey(keyId: string) {
  return useQuery({
    queryKey: apiKeyKeys.detail(keyId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ApiKey>>(`auth/api-keys/${keyId}`);
      return response.data;
    },
    enabled: Boolean(keyId),
  });
}

/** Meta shape that may carry the one-time secret warning. */
type ApiKeyMeta = ResponseMeta & { warning?: string };

/** Response shape for create/rotate: entity in `data`, secret alongside it. */
type ApiKeySecretResponse = ApiResponse<ApiKey> & {
  data: ApiKey & { apiKey?: string };
  apiKey?: string;
  meta?: ApiKeyMeta;
};

function toSecretResult(response: ApiKeySecretResponse): ApiKeySecretResult {
  const { apiKey: dataSecret, ...key } = response.data;
  const apiKey = response.apiKey ?? dataSecret ?? '';
  return {
    key: key as ApiKey,
    apiKey,
    warning: response.meta?.warning,
  };
}

export function useCreateApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateApiKeyInput) => {
      const response = await api.post<ApiKeySecretResponse>('auth/api-keys', input);
      return toSecretResult(response);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: apiKeyKeys.all }),
  });
}

export function useRevokeApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (keyId: string) => {
      await api.delete(`auth/api-keys/${keyId}`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: apiKeyKeys.all }),
  });
}

export function useRotateApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ keyId, graceHours }: RotateApiKeyInput) => {
      const response = await api.post<ApiKeySecretResponse>(
        `auth/api-keys/${keyId}/rotate`,
        graceHours != null ? { graceHours } : {}
      );
      return toSecretResult(response);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: apiKeyKeys.all }),
  });
}

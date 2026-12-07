/**
 * The provider list and the provider detail page show each provider's type.
 *
 * Both read `provider.providerType`, a field the API has never sent: the wire
 * name is `type`. Every provider therefore showed a blank "Provider Type" on its
 * page and "· N models" with no type in the list. The fixtures below are the
 * API's own shape (`type`, no `providerType`).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { ProviderList } from '../components/ProviderList';
import { ProviderDetail } from '../components/ProviderDetail';
import { PROVIDER_TYPE_LABEL_KEYS, providerTypeLabel } from '../utils/providerTypeLabel';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger');
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('../components/ModelCatalogList', () => ({ ModelCatalogList: () => null }));
vi.mock('../components/OnboardProviderDialog', () => ({ OnboardProviderDialog: () => null }));

/** A provider exactly as `GET /v1/models/providers` returns it. */
function wireProvider(overrides: Record<string, unknown> = {}) {
  return {
    providerId: 'twelvelabs',
    tenantId: 'default',
    type: 'twelvelabs',
    displayName: 'TwelveLabs',
    status: 'active',
    credentialRef: 'integration-1',
    config: { autoSyncModels: true },
    healthBand: 'unknown',
    lastHealthCheck: null,
    lastSyncedAt: '2026-10-15T18:00:00Z',
    modelCount: 3,
    autoPopulated: false,
    createdBy: 'user-1',
    createdAt: '2026-10-15T17:00:00Z',
    updatedAt: '2026-10-15T18:00:00Z',
    version: 1,
    ...overrides,
  };
}

const state = { providers: [] as unknown[], provider: undefined as unknown };
const idle = { mutate: vi.fn(), isPending: false };
vi.mock('../api', () => ({
  useProviders: () => ({ data: state.providers, isLoading: false }),
  useProvider: () => ({ data: state.provider, isLoading: false, error: null }),
  useDeleteProvider: () => idle,
  useSyncProvider: () => idle,
}));

describe('provider type display', () => {
  beforeEach(() => {
    state.providers = [];
    state.provider = undefined;
  });

  it('the list names each provider’s type', () => {
    state.providers = [
      wireProvider(),
      wireProvider({ providerId: 'bedrock', type: 'bedrock', displayName: 'Bedrock' }),
    ];
    render(<ProviderList />);
    expect(screen.getByText(/AI_MODELS\.PROVIDER_TYPES\.TWELVELABS/)).toBeInTheDocument();
    expect(screen.getByText(/AI_MODELS\.PROVIDER_TYPES\.BEDROCK/)).toBeInTheDocument();
  });

  it('the detail page names the provider’s type', () => {
    state.provider = wireProvider({
      providerId: 'aws-transcribe',
      type: 'aws-transcribe',
      displayName: 'Transcribe',
    });
    render(<ProviderDetail providerId="aws-transcribe" />);
    expect(screen.getByText('AI_MODELS.FIELDS.PROVIDER_TYPE')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.PROVIDER_TYPES.AWS_TRANSCRIBE')).toBeInTheDocument();
  });

  it('a type this build does not know shows its id, not nothing', () => {
    const t = (key: string) => `t:${key}`;
    expect(providerTypeLabel(t, 'newer-provider')).toBe('newer-provider');
    expect(providerTypeLabel(t, undefined)).toBe('');
    expect(providerTypeLabel(t, 'fal')).toBe(`t:${PROVIDER_TYPE_LABEL_KEYS.fal}`);
  });
});

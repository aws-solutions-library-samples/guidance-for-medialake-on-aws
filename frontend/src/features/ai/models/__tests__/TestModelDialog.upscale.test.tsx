/**
 * TestModelDialog — the Upscale test type.
 *
 * Offered only for a model whose catalog row declares the `upscale` capability, and
 * it replaces the synchronous Run button with the upscale panel (a job, not a test).
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { TestModelDialog, deriveTestTypes } from '../components/TestModelDialog';
import type { ProviderModel } from '../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger');
vi.mock('../api', () => ({
  useTestModel: () => ({ mutate: vi.fn(), reset: vi.fn(), isPending: false, isError: false }),
}));
vi.mock('../components/UpscalePanel', () => ({
  UpscalePanel: (props: { model: unknown }) => (
    <div data-testid="upscale-panel">{JSON.stringify(props.model)}</div>
  ),
}));
vi.mock('@/features/search/api', () => ({ useContentSearch: () => ({ data: undefined }) }));
vi.mock('@/features/asset-detail/api/playback', () => ({ resolvePlayback: vi.fn() }));

function makeModel(overrides: Partial<ProviderModel> = {}): ProviderModel {
  return {
    providerId: 'huggingface',
    providerModelId: 'seedvr2-3b',
    modelName: 'SeedVR2',
    providerName: 'Hugging Face',
    region: 'us-east-1',
    inputModalities: ['video'],
    outputModalities: ['video'],
    responseStreamingSupported: false,
    inferenceTypesSupported: [],
    status: 'active',
    lastSyncedAt: '2026-10-14T00:00:00Z',
    capabilities: ['upscale'],
    // What the service derives from the modalities alone: a test it cannot pass.
    supportedTestTypes: ['chat'],
    ...overrides,
  };
}

describe('TestModelDialog upscale', () => {
  it('derives Upscale for a model that declares the capability, whatever the modalities say', () => {
    expect(deriveTestTypes(makeModel())).toEqual(['upscale']);
  });

  it('does not offer Upscale to a model without the capability', () => {
    const plain = makeModel({ capabilities: ['chat'], providerModelId: 'other' });
    expect(deriveTestTypes(plain)).not.toContain('upscale');
  });

  it('shows the upscale panel for the model and no synchronous Run button', () => {
    render(<TestModelDialog model={makeModel()} onClose={() => {}} />);

    expect(screen.getByTestId('upscale-panel')).toHaveTextContent('"providerModelId":"seedvr2-3b"');
    expect(screen.getAllByText('AI_MODELS.TEST.TYPES.UPSCALE').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: /AI_MODELS.TEST.RUN/ })).toBeNull();
  });

  it('shows the panel even when the synchronous preflight blocks the model', () => {
    render(
      <TestModelDialog
        model={makeModel({ testBlocked: { code: 'X', message: 'm', hint: 'h' } })}
        onClose={() => {}}
      />
    );
    expect(screen.getByTestId('upscale-panel')).toBeInTheDocument();
    expect(screen.queryByText('AI_MODELS.TEST.NOT_TESTABLE')).toBeNull();
  });

  it('shows no upscale panel for a model without the capability', () => {
    render(
      <TestModelDialog
        model={makeModel({
          capabilities: ['chat'],
          inputModalities: ['text'],
          outputModalities: ['text'],
        })}
        onClose={() => {}}
      />
    );
    expect(screen.queryByTestId('upscale-panel')).toBeNull();
    expect(screen.getByRole('button', { name: /AI_MODELS.TEST.RUN/ })).toBeInTheDocument();
  });
});

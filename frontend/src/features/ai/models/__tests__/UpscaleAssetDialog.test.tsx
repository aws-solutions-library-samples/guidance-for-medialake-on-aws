/**
 * UpscaleAssetDialog — the model list comes from the catalog's `upscale` capability.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const { mockCatalog } = vi.hoisted(() => ({ mockCatalog: vi.fn() }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('../api/providerHooks', () => ({ useProviderModelsInfinite: mockCatalog }));
vi.mock('../components/UpscalePanel', () => ({
  UpscalePanel: (props: { model: { providerModelId: string }; fixedAsset: { id: string } }) => (
    <div data-testid="upscale-panel">{`${props.model.providerModelId}|${props.fixedAsset.id}`}</div>
  ),
}));

import { UpscaleAssetDialog } from '../components/UpscaleAssetDialog';

const row = (providerModelId: string, extra: Record<string, unknown> = {}) => ({
  providerId: 'huggingface',
  providerModelId,
  modelName: providerModelId,
  region: 'us-east-1',
  ...extra,
});

const asset = { id: 'asset-9', name: 'clip.mp4', type: 'video' as const };

function page(items: unknown[]) {
  return { data: { pages: [{ data: { items } }] }, isLoading: false, isError: false };
}

describe('UpscaleAssetDialog', () => {
  beforeEach(() => vi.clearAllMocks());

  it('asks the catalog for upscale models and uses the first one with the asset', () => {
    mockCatalog.mockReturnValue(page([row('model-from-catalog')]));
    render(<UpscaleAssetDialog isOpen onClose={() => {}} asset={asset} />);

    expect(mockCatalog.mock.calls[0][0]).toMatchObject({ capability: 'upscale' });
    expect(screen.getByTestId('upscale-panel')).toHaveTextContent('model-from-catalog|asset-9');
  });

  it('skips models the integration cannot invoke', () => {
    mockCatalog.mockReturnValue(
      page([
        row('blocked', { unsupportedReason: 'no' }),
        row('needs-access', { access: 'request_access' }),
      ])
    );
    render(<UpscaleAssetDialog isOpen onClose={() => {}} asset={asset} />);

    expect(screen.queryByTestId('upscale-panel')).toBeNull();
    expect(screen.getByText('AI_MODELS.TEST.UPSCALE.NO_MODELS')).toBeInTheDocument();
  });
});

/**
 * A model_reference chip on the canvas shows the model's catalog name.
 *
 * Found on a test deployment: the image-generation node read
 * "Model higgsfield-ai/soul…" instead of "SOUL V2 (Standard)".
 */
import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { renderWithProviders as render } from '@/test/utils';
import { NodeFaceParams } from '../components/NodeFaceParams';
import { modelReferenceDisplayName } from '../components/fields/modelReference';
import type { NodeFieldDescriptor } from '../api/nodeTypes';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  }),
}));
vi.mock('../components/fields/ModelReferenceField', () => ({ ModelReferenceField: () => null }));

const ITEMS = [
  {
    kind: 'providerModel',
    providerId: 'higgsfield',
    providerModelId: 'higgsfield-ai/soul/v2/standard',
    displayName: 'SOUL V2 (Standard)',
    status: 'active',
    capabilities: ['image'],
  },
  { kind: 'alias', aliasId: 'fast-image', displayName: 'Fast image', capabilities: ['image'] },
];
const useSelectable = vi.fn((): { data: typeof ITEMS } => ({ data: ITEMS }));
vi.mock('@/features/ai/models/api/aliasHooks', () => ({
  useSelectable: (c?: unknown, o?: { enabled?: boolean }) =>
    (useSelectable as unknown as (...a: unknown[]) => unknown)(c, o),
}));

const modelField = {
  name: 'model',
  type: 'model_reference',
  label: 'Model',
  required: true,
  face: true,
  capability: 'image',
} as unknown as NodeFieldDescriptor;

describe('model_reference chip label', () => {
  it('shows the catalog display name, not the provider model id', () => {
    render(
      <NodeFaceParams
        fields={[modelField]}
        fieldValues={{
          model: {
            kind: 'providerModel',
            providerId: 'higgsfield',
            providerModelId: 'higgsfield-ai/soul/v2/standard',
          },
        }}
        onCommit={vi.fn()}
      />
    );
    expect(screen.getByText('SOUL V2 (Standard)')).toBeInTheDocument();
    expect(screen.queryByText(/higgsfield-ai\/soul/)).toBeNull();
    expect(useSelectable).toHaveBeenCalledWith('image', { enabled: true });
  });

  it('resolves aliases and returns null for unknown references', () => {
    expect(
      modelReferenceDisplayName({ kind: 'alias', aliasId: 'fast-image' }, ITEMS as never)
    ).toBe('Fast image');
    expect(
      modelReferenceDisplayName(
        { kind: 'providerModel', providerId: 'bedrock', providerModelId: 'gone' },
        ITEMS as never
      )
    ).toBeNull();
    expect(modelReferenceDisplayName({ kind: 'alias', aliasId: 'x' }, undefined)).toBeNull();
  });
});

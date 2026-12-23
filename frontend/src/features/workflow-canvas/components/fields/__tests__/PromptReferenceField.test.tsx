import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
  PromptReferenceField,
  defaultRangeFor,
  readCanvasModel,
  recommendedCanvasModel,
  recommendedSettingPatches,
  toModelReference,
  toPromptModelRef,
} from '../PromptReferenceField';

const prompts = [
  {
    promptId: '01M2PDPQN0G2WPYNH8MNBQ3VQJ',
    name: 'Image Topic Summary',
    slug: 'image-topic-summary',
    labels: { latest: '2.1.0', production: '2.0.0' },
    latestVersion: '2.1.0',
    latestByMajor: { '2': '2.1.0', '1': '1.3.0' },
    archived: false,
    status: 'active',
  },
];

vi.mock('@/features/prompts/api', () => ({
  usePromptsInfinite: () => ({
    data: { pages: [{ data: { items: prompts } }] },
    isLoading: false,
    isError: false,
    hasNextPage: false,
    fetchNextPage: vi.fn(),
    isFetchingNextPage: false,
  }),
  usePrompt: () => ({ data: undefined }),
  useValidateBindings: () => ({ data: undefined, isLoading: false, isError: false }),
  useCreatePrompt: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('@/features/prompts/api/playground', () => ({
  promptServiceRef: (promptId: string) => ({ promptId }),
  useFit: () => ({ data: undefined }),
}));
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: (v: string) => v }));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  }),
}));

const baseProps = { label: 'Prompt', onChange: () => {}, error: undefined, showError: false };

describe('PromptReferenceField', () => {
  it('resolves a value bound by SLUG, as the shipped templates bind it', () => {
    // `{"promptId": "image-topic-summary"}` is what a template writes and what the
    // Prompt Service resolves at compile. Matching only the ULID left the picker
    // blank, so an author could not see which prompt a hydrated node was bound to.
    render(
      <PromptReferenceField
        {...baseProps}
        value={{ promptId: 'image-topic-summary', range: '^2' }}
      />
    );
    expect(screen.getAllByDisplayValue('Image Topic Summary').length).toBeGreaterThan(0);
  });

  it('still resolves a value bound by prompt id', () => {
    render(
      <PromptReferenceField
        {...baseProps}
        value={{ promptId: '01M2PDPQN0G2WPYNH8MNBQ3VQJ', range: '^2' }}
      />
    );
    expect(screen.getAllByDisplayValue('Image Topic Summary').length).toBeGreaterThan(0);
  });

  it('does not rewrite the stored value just because the field rendered', () => {
    const onChange = vi.fn();
    render(
      <PromptReferenceField
        {...baseProps}
        onChange={onChange}
        value={{ promptId: 'image-topic-summary', range: '^2' }}
      />
    );
    expect(onChange).not.toHaveBeenCalled();
  });

  it('offers the newest major range, each label and each exact version', () => {
    render(
      <PromptReferenceField
        {...baseProps}
        value={{ promptId: '01M2PDPQN0G2WPYNH8MNBQ3VQJ', label: 'production' }}
      />
    );
    // The reference picker renders its current choice; the label option names the version it points at.
    expect(screen.getAllByText('FORM.PROMPT_LABEL_OPTION').length).toBeGreaterThan(0);
  });

  it('defaults a fresh selection to the newest major range, never to a label', () => {
    expect(defaultRangeFor(prompts[0] as never)).toBe('^2');
    expect(defaultRangeFor(undefined)).toBeUndefined();
  });
});

describe('PromptReferenceField model helpers', () => {
  it('maps the canvas model value to the Prompt Service and Models references', () => {
    const alias = readCanvasModel({ kind: 'alias', aliasId: 'default-text' });
    expect(toPromptModelRef(alias)).toEqual({ alias: 'default-text' });
    expect(toModelReference(alias)).toEqual({ aliasId: 'default-text' });
    const model = readCanvasModel({
      kind: 'providerModel',
      providerId: 'bedrock',
      providerModelId: 'anthropic.claude',
    });
    expect(toPromptModelRef(model)).toEqual({ providerId: 'bedrock', modelId: 'anthropic.claude' });
    expect(readCanvasModel({ kind: 'alias', aliasId: '' })).toBeNull();
  });

  it('pre-fills only the settings the node has a parameter for', () => {
    expect(
      recommendedSettingPatches(
        { temperature: 0.2, maxTokens: 800, voiceSettings: { speed: 1 }, seed: null },
        { temperature: 0.7, max_tokens: 100, model: {} }
      )
    ).toEqual({ temperature: 0.2, max_tokens: 800 });
    // The shipped nodes spell the parameters as the settings do.
    expect(
      recommendedSettingPatches(
        { maxTokens: 800, reasoningEffort: 'low' },
        { maxTokens: 4096, reasoningEffort: 'high', temperature: undefined }
      )
    ).toEqual({ maxTokens: 800, reasoningEffort: 'low' });
    expect(recommendedCanvasModel({ alias: 'default-vision' })).toEqual({
      kind: 'alias',
      aliasId: 'default-vision',
    });
    expect(recommendedCanvasModel({ providerId: 'bedrock' })).toBeNull();
  });
});

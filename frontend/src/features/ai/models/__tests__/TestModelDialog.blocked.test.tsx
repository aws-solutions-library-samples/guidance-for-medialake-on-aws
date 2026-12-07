/**
 * TestModelDialog — a model with no synchronous test.
 *
 * AudioShake rows are async-only: `deriveTestTypes` yields no type and the server
 * sends `testBlocked`. The dialog must show the blocked panel — not an empty
 * test-type picker, a prompt box, or a Run button that sends a type the model
 * was never offered.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { TestModelDialog } from '../components/TestModelDialog';
import type { ProviderModel } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger');

const mockMutate = vi.fn();
vi.mock('../api', () => ({
  useTestModel: () => ({ mutate: mockMutate, reset: vi.fn(), isPending: false, isError: false }),
}));
vi.mock('@/features/search/api', () => ({
  useContentSearch: () => ({ data: undefined }),
}));
vi.mock('@/features/asset-detail/api/playback', () => ({
  resolvePlayback: vi.fn(),
}));

function makeModel(overrides: Partial<ProviderModel> = {}): ProviderModel {
  return {
    providerId: 'audioshake',
    providerModelId: 'vocals',
    modelName: 'Vocals',
    providerName: 'AudioShake',
    region: '',
    inputModalities: ['audio', 'video'],
    outputModalities: ['audio'],
    responseStreamingSupported: false,
    inferenceTypesSupported: [],
    status: 'active',
    lastSyncedAt: '2026-10-14T00:00:00Z',
    supportedTestTypes: [],
    testBlocked: {
      code: 'ASYNC_ONLY',
      message: 'AudioShake models run as asynchronous tasks.',
      hint: 'Run it from a pipeline instead.',
    },
    ...overrides,
  };
}

const notTestablePanel = () =>
  screen.getByText('AI_MODELS.TEST.NOT_TESTABLE').closest('[role="status"]');

describe('TestModelDialog — no synchronous test', () => {
  it('shows the blocked panel and nothing to pick or run for an AudioShake model', async () => {
    render(<TestModelDialog model={makeModel()} onClose={() => {}} />);

    const panel = notTestablePanel();
    expect(panel).toHaveTextContent('ASYNC_ONLY');
    expect(panel).toHaveTextContent('AudioShake models run as asynchronous tasks.');
    expect(panel).toHaveTextContent('Run it from a pipeline instead.');

    expect(screen.queryByRole('button', { name: /AI_MODELS.TEST.TYPE_LABEL/ })).toBeNull();
    expect(screen.queryByLabelText('AI_MODELS.TEST.PROMPT_LABEL')).toBeNull();
    expect(screen.getByRole('button', { name: /AI_MODELS.TEST.RUN/ })).toBeDisabled();
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('still says the model is not testable when the server omits testBlocked', () => {
    render(<TestModelDialog model={makeModel({ testBlocked: undefined })} onClose={() => {}} />);

    expect(notTestablePanel()).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /AI_MODELS.TEST.TYPE_LABEL/ })).toBeNull();
    expect(screen.getByRole('button', { name: /AI_MODELS.TEST.RUN/ })).toBeDisabled();
  });

  it('keeps the picker and a runnable default for a model that has test types', () => {
    render(
      <TestModelDialog
        model={makeModel({
          providerId: 'bedrock',
          providerModelId: 'anthropic.claude-3-haiku',
          inputModalities: ['text'],
          outputModalities: ['text'],
          supportedTestTypes: ['chat'],
          testBlocked: undefined,
        })}
        onClose={() => {}}
      />
    );

    expect(screen.queryByText('AI_MODELS.TEST.NOT_TESTABLE')).toBeNull();
    expect(screen.getByRole('button', { name: /AI_MODELS.TEST.TYPE_LABEL/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /AI_MODELS.TEST.RUN/ })).toBeEnabled();
  });
});

/**
 * TestPipelineDialog — Unit Tests (draft-test flow).
 *
 * Covers: JSON payload validation, submit snapshots a draft then starts the
 * test run from it, success stores execution ARN + ID in Zustand,
 * past-input mode sends sourceExecutionId (never the blob), cancel/close.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import {
  TestPipelineDialog,
  validateJsonPayload,
  type TestPipelineDialogNode,
} from '../components/TestPipelineDialog';
import { __resetDeploymentStore, __getDeploymentStoreSnapshot } from '../store/deploymentSlice';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const mockApiPost = vi.fn();
const mockApiGet = vi.fn();
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: {
      post: (...args: unknown[]) => mockApiPost(...args),
      get: (...args: unknown[]) => mockApiGet(...args),
    },
  };
});

// The past-run picker uses the pipelines executions list machinery — stub it
// so these unit tests do not exercise the list endpoint.
const { pastRuns } = vi.hoisted(() => ({ pastRuns: { value: [] as unknown[] } }));
vi.mock('@/features/pipelines', () => ({
  useExecutions: () => ({ data: pastRuns.value, isLoading: false }),
}));

// Test fixtures / helpers

const NODES: TestPipelineDialogNode[] = [
  { id: 'n1', alias: 'trigger', label: 'Manual Trigger' },
  { id: 'n2', alias: 'transform', label: 'Transform' },
];

function renderWithClient(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

/** Queue the two-step happy path: draft snapshot, then test start. */
function mockDraftTestHappyPath() {
  mockApiPost.mockImplementation((url: string) => {
    if (url.endsWith('/drafts')) {
      return Promise.resolve({
        data: {
          draftId: 'draft_abc',
          pipelineId: 'pipe-1',
          pipelineDigest: 'sha256:x',
          createdAt: '2026-07-13T00:00:00Z',
        },
      });
    }
    return Promise.resolve({
      data: {
        status: 'started',
        executionArn: 'arn:aws:states:::exec:1',
        testExecutionId: 'test_1',
      },
    });
  });
}

// Helpers tests

describe('validateJsonPayload', () => {
  it('accepts valid JSON objects', () => {
    const out = validateJsonPayload('{"x": 1}');
    expect(out.ok).toBe(true);
    if (out.ok) expect(out.value).toEqual({ x: 1 });
  });

  it('accepts empty input as {}', () => {
    const out = validateJsonPayload('   ');
    expect(out.ok).toBe(true);
    if (out.ok) expect(out.value).toEqual({});
  });

  it('rejects syntactically invalid JSON', () => {
    expect(validateJsonPayload('{invalid}').ok).toBe(false);
    expect(validateJsonPayload('{"x": }').ok).toBe(false);
  });

  it('accepts JSON arrays and primitives', () => {
    expect(validateJsonPayload('[1,2,3]').ok).toBe(true);
    expect(validateJsonPayload('"hello"').ok).toBe(true);
    expect(validateJsonPayload('null').ok).toBe(true);
  });
});

// Component tests

describe('TestPipelineDialog', () => {
  beforeEach(() => {
    __resetDeploymentStore();
    mockApiPost.mockReset();
    mockApiGet.mockReset();
  });

  it('does not render when closed', () => {
    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen={false} onClose={vi.fn()} nodes={NODES} />
    );
    expect(screen.queryByText('TEST.DIALOG_TITLE')).not.toBeInTheDocument();
  });

  it('renders title and submit button when open', () => {
    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={vi.fn()} nodes={NODES} />
    );
    expect(screen.getByText('TEST.DIALOG_TITLE')).toBeInTheDocument();
    expect(screen.getByTestId('test-submit-button')).toBeInTheDocument();
  });

  it('disables submit and shows error when JSON is invalid', () => {
    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={vi.fn()} nodes={NODES} />
    );

    const textarea = document.querySelector('textarea');
    expect(textarea).not.toBeNull();
    fireEvent.change(textarea!, { target: { value: '{invalid}' } });

    expect(screen.getByTestId('test-payload-error')).toBeInTheDocument();
    expect(screen.getByTestId('test-submit-button')).toBeDisabled();
  });

  it('snapshots a draft then starts the test, storing ARN + ID on success', async () => {
    const onClose = vi.fn();
    mockDraftTestHappyPath();

    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={onClose} nodes={NODES} />
    );

    const textarea = document.querySelector('textarea');
    expect(textarea).not.toBeNull();
    fireEvent.change(textarea!, { target: { value: '{"foo":"bar"}' } });
    fireEvent.click(screen.getByTestId('test-submit-button'));

    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledTimes(2);
    });

    // Call 1: snapshot the canvas into a DRAFT# item.
    const [draftUrl] = mockApiPost.mock.calls[0];
    expect(draftUrl).toBe('pipelines/pipe-1/drafts');

    // Call 2: start the test FROM the draft.
    const [testUrl, testBody] = mockApiPost.mock.calls[1];
    expect(testUrl).toBe('pipelines/pipe-1/drafts/draft_abc/test');
    expect(testBody).toEqual({
      test_payload: { foo: 'bar' },
      source_execution_id: null,
      start_from: null,
      stop_at: null,
      timeout_seconds: 120,
    });

    await waitFor(() => {
      const state = __getDeploymentStoreSnapshot().pipelines['pipe-1'];
      expect(state?.lastTestExecutionArn).toBe('arn:aws:states:::exec:1');
      expect(state?.lastTestExecutionId).toBe('test_1');
    });

    expect(onClose).toHaveBeenCalled();
  });

  it('does not call the API when JSON is invalid', () => {
    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={vi.fn()} nodes={NODES} />
    );

    const textarea = document.querySelector('textarea');
    expect(textarea).not.toBeNull();
    fireEvent.change(textarea!, { target: { value: 'not json' } });

    const btn = screen.getByTestId('test-submit-button');
    fireEvent.click(btn);
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it('closes on cancel without calling the API', () => {
    const onClose = vi.fn();
    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={onClose} nodes={NODES} />
    );

    // Cancel lives in the `common` namespace, so the call site qualifies it and
    // the identity `t` mock above renders the prefixed key verbatim.
    fireEvent.click(screen.getByText('common:ACTIONS.CANCEL'));
    expect(onClose).toHaveBeenCalled();
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it('past-input mode requires a selection before submit', async () => {
    renderWithClient(
      <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={vi.fn()} nodes={NODES} />
    );

    // Switch to past-run input mode.
    fireEvent.click(screen.getByText('TEST.INPUT_MODE_PAST'));
    await waitFor(() => {
      expect(screen.getByTestId('test-past-input-empty')).toBeInTheDocument();
    });

    // No past run selected → submit disabled, no API calls.
    expect(screen.getByTestId('test-submit-button')).toBeDisabled();
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it('names past runs by local date and status word, not the raw timestamp', async () => {
    pastRuns.value = [
      { executionId: 'e-1', startTime: '2026-12-11T02:22:54.896000Z', status: 'succeeded' },
    ];
    try {
      renderWithClient(
        <TestPipelineDialog pipelineId="pipe-1" isOpen onClose={vi.fn()} nodes={NODES} />
      );
      fireEvent.click(screen.getByText('TEST.INPUT_MODE_PAST'));
      await waitFor(() => {
        expect(document.body.textContent).toContain('PIPELINES.EXECUTIONS.STATUS.SUCCEEDED');
      });
      expect(document.body.textContent).not.toContain('2026-12-11T02:22:54');
      expect(document.body.textContent).toContain('2026');
    } finally {
      pastRuns.value = [];
    }
  });
});

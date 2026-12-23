/**
 * The real thread: generated media is shown from
 * `media.generated` parts only, and once per output.
 *
 * The canned run calls `generate_image`, whose result carries a job with its
 * outputs, then streams the runtime's parts for it: a keyless part, a keyed one
 * and the same keyed one again. The tool card must not read the job out of the
 * tool payload, and the thread must show one card, at the keyed part.
 */
import { useEffect, useRef, useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { of } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (_k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? _k }),
}));
vi.mock('../MarkdownText', () => ({ MarkdownText: () => null }));

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...a: unknown[]) => get(...a) },
}));

vi.mock('../ChatAssetCard', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../ChatAssetCard')>();
  return {
    ...actual,
    ChatAssetCard: () => null,
    ChatGeneratedMediaCard: ({
      media,
      sourceAssetIds,
    }: {
      media: { key?: string };
      sourceAssetIds?: readonly string[];
    }) => (
      <div data-testid="generated">
        {media.key}|{(sourceAssetIds ?? []).join(',')}
      </div>
    ),
    ChatPendingMediaCard: ({ job }: { job: { jobId: string } }) => (
      <div data-testid="pending">{job.jobId}</div>
    ),
  };
});

import { AssistantThread } from '../AssistantThread';
import { ThreadQueryProvider } from './ThreadQueryProvider';

const JOB = {
  jobId: 'j1',
  status: 'succeeded',
  mediaOutputs: [{ url: 'https://b/0?X-Amz-Expires=900&X-Amz-Date=20990101T000000Z', s3Key: 'k0' }],
};

const media = (id: string, payload: Record<string, unknown>) => ({
  type: 'CUSTOM',
  name: 'ml.part',
  value: {
    id,
    type: 'media.generated',
    version: '1.0.0',
    payload: { jobId: 'j1', toolCallId: 'c1', sourceAssetIds: ['ast-1'], ...payload },
  },
});

class GenerationAgent extends AbstractAgent {
  run(_input: RunAgentInput) {
    void _input;
    return of(
      { type: 'RUN_STARTED', threadId: 't1', runId: 'r1' },
      { type: 'TOOL_CALL_START', toolCallId: 'c1', toolCallName: 'medialake-api___generate_image' },
      {
        type: 'TOOL_CALL_ARGS',
        toolCallId: 'c1',
        delta: JSON.stringify({ input: { prompt: 'a goal', image: { assetId: 'ast-arg' } } }),
      },
      { type: 'TOOL_CALL_END', toolCallId: 'c1' },
      {
        type: 'TOOL_CALL_RESULT',
        toolCallId: 'c1',
        messageId: 'tool-1',
        content: JSON.stringify({ data: JOB }),
      },
      media('p1', { jobStatus: 'processing' }),
      media('p2', { jobStatus: 'succeeded', storageKey: 'k0' }),
      media('p3', { jobStatus: 'succeeded', storageKey: 'k0' }),
      { type: 'RUN_FINISHED', threadId: 't1', runId: 'r1' }
    ) as never;
  }
}

function Harness() {
  const [agent] = useState(() => new GenerationAgent());
  const runtime = useAgUiRuntime({ agent });
  const sent = useRef(false);
  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    runtime.thread.append?.({ role: 'user', content: [{ type: 'text', text: 'make a goal' }] });
  }, [runtime]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

describe('generated media in the thread', () => {
  it('renders one card per output from the parts, never from the tool payload', async () => {
    get.mockResolvedValue({ data: JOB });
    render(<Harness />);
    await waitFor(() => expect(screen.getAllByTestId('generated')).toHaveLength(1), {
      timeout: 3000,
    });
    // The part's sources, not the tool call's arguments.
    expect(screen.getByTestId('generated')).toHaveTextContent('k0|ast-1');
    expect(screen.queryByTestId('pending')).toBeNull();
    expect(get).toHaveBeenCalledWith('models/jobs/j1');
  });
});

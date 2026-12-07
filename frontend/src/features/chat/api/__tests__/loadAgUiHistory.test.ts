/**
 * `loadAgUiHistory` expands stored Converse blocks into AG-UI messages.
 *
 * This used to flatten history to prose and **drop tool-result turns entirely**,
 * which is why a reloaded session showed the assistant talking about a generated
 * image with no card beneath it. `fromAgUiMessages` turns `toolCalls` and
 * `role: 'tool'` messages into assistant-ui tool-call parts. Generated media is
 * restored from stored `media.generated` parts, carried as `mlParts`.
 *
 * The mapping follows Converse, where a tool RESULT arrives on a **user** message.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const getMock = vi.fn();
vi.mock('@/shared/api', () => ({ api: { get: (...a: unknown[]) => getMock(...a) } }));

import { loadAgUiHistory } from '../sessionsClient';

let seq = 0;
const part = (type: string, payload: Record<string, unknown>) => ({
  id: `p-${(seq += 1)}`,
  type,
  version: '1.0.0',
  payload,
});
const text = (t: string) => part('text', { text: t });

/** Message: sequence, role, parts, createdAt. */
const serverMessage = (sequence: number, role: string, parts: unknown[], createdAt: string) => ({
  sequence,
  role,
  parts,
  runId: 'run-1',
  createdAt,
});

function respond(items: unknown[]) {
  // MessageList: oldest first, with pagination.
  getMock.mockResolvedValue({ data: { items, pagination: { hasMore: false, pageSize: 20 } } });
}

describe('loadAgUiHistory', () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it('reads the messages route', async () => {
    respond([]);
    await loadAgUiHistory('s1');
    expect(getMock.mock.calls[0][0]).toBe('agents/sessions/s1/messages');
  });

  it('keeps prose turns in order', async () => {
    respond([
      serverMessage(1, 'user', [text('build me a workflow')], '2026-01-01T00:00:01Z'),
      serverMessage(2, 'assistant', [text('Here are the nodes.')], '2026-01-01T00:00:03Z'),
    ]);
    const messages = await loadAgUiHistory('s1');
    expect(messages).toEqual([
      { id: 's1:1', role: 'user', content: 'build me a workflow' },
      { id: 's1:2', role: 'assistant', content: 'Here are the nodes.' },
    ]);
  });

  it('turns a tool.call part into an assistant message with toolCalls', async () => {
    respond([
      serverMessage(
        1,
        'assistant',
        [
          text('Generating that now.'),
          part('tool.call', {
            toolCallId: 'tu-1',
            toolId: 'medialake-api___generate_image',
            gatewayToolName: 'medialake-api___generate_image',
            arguments: { prompt: 'lighthouse' },
          }),
        ],
        '2026-01-01T00:00:01Z'
      ),
    ]);
    const [message] = await loadAgUiHistory('s1');
    expect(message).toMatchObject({
      id: 's1:1',
      role: 'assistant',
      content: 'Generating that now.',
      toolCalls: [
        {
          id: 'tu-1',
          type: 'function',
          function: {
            name: 'medialake-api___generate_image',
            arguments: JSON.stringify({ prompt: 'lighthouse' }),
          },
        },
      ],
    });
  });

  it('turns a tool.result part into a tool message rather than dropping it', async () => {
    const payload = JSON.stringify({
      data: { jobId: 'job-1', mediaOutputs: [{ s3Key: 'k.png' }] },
    });
    respond([
      serverMessage(
        2,
        'tool',
        [part('tool.result', { toolCallId: 'tu-1', status: 'ok', content: payload })],
        '2026-01-01T00:00:02Z'
      ),
    ]);
    const [message] = await loadAgUiHistory('s1');
    expect(message).toEqual({
      id: 's1:2-tool-0',
      role: 'tool',
      toolCallId: 'tu-1',
      content: payload,
    });
  });

  it('keeps a tool result after the call it answers', async () => {
    respond([
      serverMessage(
        1,
        'assistant',
        [part('tool.call', { toolCallId: 'tu-1', toolId: 't', gatewayToolName: 'generate_image' })],
        '2026-01-01T00:00:01Z'
      ),
      serverMessage(
        2,
        'tool',
        [part('tool.result', { toolCallId: 'tu-1', status: 'ok', content: '{}' })],
        '2026-01-01T00:00:02Z'
      ),
    ]);
    const messages = await loadAgUiHistory('s1');
    expect(messages.map((m) => m.role)).toEqual(['assistant', 'tool']);
  });

  it('never emits an empty tool result body', async () => {
    respond([
      serverMessage(
        2,
        'tool',
        [part('tool.result', { toolCallId: 'tu-1', status: 'ok', content: '' })],
        '2026-01-01T00:00:02Z'
      ),
    ]);
    const [message] = await loadAgUiHistory('s1');
    expect((message as { content: string }).content.length).toBeGreaterThan(0);
  });

  it('skips part types history does not render', async () => {
    respond([
      serverMessage(
        1,
        'assistant',
        [text('Here.'), part('media.asset', { assetId: 'a-1' })],
        '2026-01-01T00:00:01Z'
      ),
    ]);
    const [message] = await loadAgUiHistory('s1');
    expect(message).toEqual({ id: 's1:1', role: 'assistant', content: 'Here.' });
  });

  it('keeps media.generated parts on the message that carried them', async () => {
    const media = part('media.generated', {
      jobId: 'j1',
      jobStatus: 'succeeded',
      toolCallId: 'tu-1',
      sourceAssetIds: ['a-1'],
      storageKey: 'k1',
    });
    respond([
      serverMessage(3, 'assistant', [media], '2026-01-01T00:00:03Z'),
      serverMessage(4, 'assistant', [media, text('Done.')], '2026-01-01T00:00:04Z'),
    ]);
    const messages = await loadAgUiHistory('s1');
    expect(messages).toEqual([
      { id: 's1:3', role: 'assistant', content: '', mlParts: [media] },
      { id: 's1:4', role: 'assistant', content: 'Done.', mlParts: [media] },
    ]);
  });

  it('returns an empty array when there is no history', async () => {
    respond([]);
    expect(await loadAgUiHistory('s1')).toEqual([]);
  });
});

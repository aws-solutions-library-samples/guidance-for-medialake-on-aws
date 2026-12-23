import { describe, expect, it } from 'vitest';
import { fromAgUiMessages } from '@assistant-ui/react-ag-ui';

import {
  groupTurns,
  parseShape,
  parseSummary,
  shapeSignature,
  summarizeTurn,
  summarySignature,
  wholeSeconds,
} from '../turns';

// The shape `loadAgUiHistory` writes (sessionsClient.ts): one assistant message per stored
// event, tool results as separate `tool` messages.
const STORED = [
  { id: 'e1', role: 'user', content: 'find qa-seed' },
  {
    id: 'e2',
    role: 'assistant',
    toolCalls: [
      { id: 'c1', type: 'function', function: { name: 'search_assets', arguments: '{"q":"qa"}' } },
    ],
  },
  { id: 'e3', role: 'tool', toolCallId: 'c1', content: '{"results":[]}' },
  {
    id: 'e4',
    role: 'assistant',
    content: 'Let me look closer',
    toolCalls: [
      { id: 'c2', type: 'function', function: { name: 'get_asset', arguments: '{"id":"a"}' } },
    ],
  },
  { id: 'e5', role: 'tool', toolCallId: 'c2', content: '{"id":"a"}' },
  { id: 'e6', role: 'assistant', content: 'Found it.' },
  { id: 'e7', role: 'user', content: 'thanks' },
  { id: 'e8', role: 'assistant', content: 'Welcome.' },
];

describe('groupTurns', () => {
  it('puts consecutive assistant messages in one turn and splits at a user message', () => {
    const thread = fromAgUiMessages(STORED as never);
    const turns = groupTurns(thread.map((m) => ({ id: m.id ?? '', role: m.role })));
    expect(turns.map((t) => (t.kind === 'assistant' ? t.indices.length : 'single'))).toEqual([
      'single',
      3,
      'single',
      1,
    ]);
    // every message id is still in exactly one turn
    const ids = turns.flatMap((t) => (t.kind === 'assistant' ? t.ids : [t.id]));
    expect(ids).toEqual(thread.map((m) => m.id));
  });

  it('keeps a lone assistant message as its own turn and never merges across a user message', () => {
    const turns = groupTurns([
      { id: 'a', role: 'assistant' },
      { id: 'u', role: 'user' },
      { id: 'b', role: 'assistant' },
    ]);
    expect(turns).toHaveLength(3);
  });

  it('round-trips the shape through a string selector value', () => {
    const shape = [
      { id: 'a', role: 'user' },
      { id: 'b', role: 'assistant' },
    ];
    expect(parseShape(shapeSignature(shape))).toEqual(shape);
    expect(parseShape('')).toEqual([]);
  });
});

describe('summarizeTurn', () => {
  it('counts the tool steps of every message in the turn and flags failure and running', () => {
    const thread = fromAgUiMessages(STORED as never);
    const turn = groupTurns(thread.map((m) => ({ id: m.id ?? '', role: m.role })))[1];
    if (turn.kind !== 'assistant') throw new Error('expected an assistant turn');
    const summary = summarizeTurn(thread as never, turn.indices);
    expect(summary.steps).toBe(2);
    expect(summary.running).toBe(false);
    expect(summary.failed).toBe(0);
    expect(summary.durationMs).toBeNull();

    const failing = summarizeTurn(
      [
        {
          content: [
            { type: 'tool-call', isError: true },
            { type: 'tool-call', status: { type: 'running' } },
            { type: 'reasoning' },
          ],
          metadata: { timing: { totalStreamTime: 1500 } },
        },
        { content: [], metadata: { timing: { totalStreamTime: 2000 } } },
      ],
      [0, 1]
    );
    expect(failing).toMatchObject({
      steps: 2,
      running: true,
      failed: 1,
      durationMs: 3500,
      thought: true,
    });
  });

  it('is running while a message of the turn runs, though its tool parts carry no status', () => {
    const running = summarizeTurn(
      [{ status: { type: 'running' }, content: [{ type: 'tool-call' }, { type: 'tool-call' }] }],
      [0]
    );
    expect(running.running).toBe(true);
    const done = summarizeTurn(
      [{ status: { type: 'complete' }, content: [{ type: 'tool-call' }] }],
      [0]
    );
    expect(done.running).toBe(false);
  });

  it('round-trips through a string signature', () => {
    const summary = { steps: 3, running: true, failed: 1, durationMs: 4200, thought: true };
    expect(parseSummary(summarySignature(summary))).toEqual(summary);
    const none = { steps: 0, running: false, failed: 0, durationMs: null, thought: false };
    expect(parseSummary(summarySignature(none))).toEqual(none);
  });

  it('rounds time to whole seconds, at least one', () => {
    expect(wholeSeconds(120)).toBe(1);
    expect(wholeSeconds(12_400)).toBe(12);
  });
});

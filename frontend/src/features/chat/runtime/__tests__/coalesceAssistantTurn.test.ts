/**
 * One assistant turn, one message id. See coalesceAssistantTurn for why the server's
 * split ids broke every approval of a tool called after text.
 */
import { describe, expect, it } from 'vitest';
import type { BaseEvent } from '@ag-ui/core';

import {
  coalesceAssistantTurnStream,
  createAssistantTurnCoalescer,
} from '../coalesceAssistantTurn';

const ev = (e: Record<string, unknown>) => e as unknown as BaseEvent;

describe('createAssistantTurnCoalescer', () => {
  it('re-parents a tool call made after text onto the text message', () => {
    const c = createAssistantTurnCoalescer();
    c(ev({ type: 'RUN_STARTED' }));
    c(ev({ type: 'TEXT_MESSAGE_START', messageId: 'A', role: 'assistant' }));
    const start = c(ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' }));
    expect((start as unknown as { parentMessageId: string }).parentMessageId).toBe('A');
  });

  it('folds the aliased message into the text message in snapshots', () => {
    const c = createAssistantTurnCoalescer();
    c(ev({ type: 'TEXT_MESSAGE_START', messageId: 'A' }));
    c(ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' }));
    const snap = c(
      ev({
        type: 'MESSAGES_SNAPSHOT',
        messages: [
          { id: 'u', role: 'user', content: 'go' },
          { id: 'A', role: 'assistant', content: 'saving now' },
          { id: 'B', role: 'assistant', content: '', toolCalls: [{ id: 't1' }] },
        ],
      })
    ) as unknown as { messages: Array<{ id: string; toolCalls?: unknown[]; content?: string }> };
    expect(snap.messages.map((m) => m.id)).toEqual(['u', 'A']);
    expect(snap.messages[1]).toMatchObject({ content: 'saving now', toolCalls: [{ id: 't1' }] });
  });

  it('leaves a tool call with no preceding text alone', () => {
    const c = createAssistantTurnCoalescer();
    const start = ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' });
    expect(c(start)).toBe(start);
  });

  it('anchors a turn with no text on its first tool call', () => {
    const c = createAssistantTurnCoalescer();
    const first = ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' });
    expect(c(first)).toBe(first);
    const second = c(ev({ type: 'TOOL_CALL_START', toolCallId: 't2', parentMessageId: 'C' }));
    expect((second as unknown as { parentMessageId: string }).parentMessageId).toBe('B');
    const snap = c(
      ev({
        type: 'MESSAGES_SNAPSHOT',
        messages: [
          { id: 'B', role: 'assistant', toolCalls: [{ id: 't1' }] },
          { id: 'C', role: 'assistant', toolCalls: [{ id: 't2' }] },
        ],
      })
    ) as unknown as { messages: Array<{ id: string; toolCalls?: unknown[] }> };
    expect(snap.messages).toEqual([
      { id: 'B', role: 'assistant', toolCalls: [{ id: 't1' }, { id: 't2' }] },
    ]);
  });

  it('starts a new anchor after a tool result', () => {
    const c = createAssistantTurnCoalescer();
    c(ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' }));
    c(ev({ type: 'TOOL_CALL_RESULT', toolCallId: 't1', messageId: 'r' }));
    const next = ev({ type: 'TOOL_CALL_START', toolCallId: 't2', parentMessageId: 'C' });
    expect(c(next)).toBe(next);
  });

  it('does not merge across a tool result (the next message is a new turn)', () => {
    const c = createAssistantTurnCoalescer();
    c(ev({ type: 'TEXT_MESSAGE_START', messageId: 'A' }));
    c(ev({ type: 'TOOL_CALL_RESULT', toolCallId: 't0', messageId: 'r' }));
    const start = ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' });
    expect(c(start)).toBe(start);
  });

  it('forgets aliases when a new run starts', () => {
    const c = createAssistantTurnCoalescer();
    c(ev({ type: 'TEXT_MESSAGE_START', messageId: 'A' }));
    c(ev({ type: 'TOOL_CALL_START', toolCallId: 't1', parentMessageId: 'B' }));
    c(ev({ type: 'RUN_STARTED' }));
    const snap = ev({
      type: 'MESSAGES_SNAPSHOT',
      messages: [
        { id: 'A', role: 'assistant' },
        { id: 'B', role: 'assistant' },
      ],
    });
    expect(c(snap)).toBe(snap);
  });
});

describe('coalesceAssistantTurnStream', () => {
  async function read(res: Response) {
    return await res.text();
  }

  it('rewrites frames split across chunks and passes others byte-for-byte', async () => {
    const frames = [
      'data: {"type": "RUN_STARTED"}',
      'data: {"type": "TEXT_MESSAGE_START", "messageId": "A"}',
      'data: {"type": "TOOL_CALL_START", "toolCallId": "t1", "parentMessageId": "B"}',
      ': keep-alive comment',
    ];
    const raw = frames.join('\n\n') + '\n\n';
    const enc = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        // Split mid-frame to exercise buffering.
        controller.enqueue(enc.encode(raw.slice(0, 40)));
        controller.enqueue(enc.encode(raw.slice(40)));
        controller.close();
      },
    });
    const text = await read(coalesceAssistantTurnStream(new Response(body)));
    const out = text.split('\n\n');
    expect(out[0]).toBe(frames[0]);
    expect(out[1]).toBe(frames[1]);
    expect(JSON.parse(out[2].slice(5))).toMatchObject({ parentMessageId: 'A' });
    expect(out[3]).toBe(frames[3]);
  });

  it('handles CRLF framing without buffering the whole stream', async () => {
    const raw =
      'data: {"type": "TEXT_MESSAGE_START", "messageId": "A"}\r\n\r\n' +
      'data: {"type": "TOOL_CALL_START", "toolCallId": "t1", "parentMessageId": "B"}\r\n\r\n';
    const text = await read(coalesceAssistantTurnStream(new Response(raw)));
    const out = text.split('\r\n\r\n');
    expect(JSON.parse(out[1].slice(5))).toMatchObject({ parentMessageId: 'A' });
  });

  it('drops the runtime keepalive, which has done its job on arrival', async () => {
    const raw =
      'data: {"type": "RUN_STARTED", "threadId": "t", "runId": "r"}\n\n' +
      'data: {"type": "CUSTOM", "name": "medialake.heartbeat", "value": {}}\n\n' +
      'data: {"type": "CUSTOM", "name": "ml.part", "value": {"id": "p"}}\n\n';
    const text = await read(coalesceAssistantTurnStream(new Response(raw)));
    expect(text).not.toContain('medialake.heartbeat');
    expect(text).toContain('RUN_STARTED');
    expect(text).toContain('ml.part');
  });

  it('returns an error response untouched', () => {
    const res = new Response('nope', { status: 500 });
    expect(coalesceAssistantTurnStream(res)).toBe(res);
  });

  it('keeps a text-less turn of browser and server tool calls on one message', async () => {
    // The stream a live run sent (ids shortened): `skills`, then `canvas_get_pipeline`
    // beside `list_nodes`, no text and no tool result, each call under its own parent.
    // Split across three messages, the continuation put the canvas answer before an
    // assistant message, and ag-ui-strands refused it with PENDING_INTERRUPTS.
    const raw = [
      { type: 'RUN_STARTED', threadId: 'th', runId: 'r1' },
      {
        type: 'TOOL_CALL_START',
        toolCallId: 'skills1',
        toolCallName: 'skills',
        parentMessageId: 'M1',
      },
      {
        type: 'TOOL_CALL_ARGS',
        toolCallId: 'skills1',
        delta: '{"skill_name": "pipeline-authoring"}',
      },
      { type: 'TOOL_CALL_END', toolCallId: 'skills1' },
      {
        type: 'TOOL_CALL_START',
        toolCallId: 'canvas1',
        toolCallName: 'canvas_get_pipeline',
        parentMessageId: 'M2',
      },
      {
        type: 'TOOL_CALL_START',
        toolCallId: 'nodes1',
        toolCallName: 'medialake-api___list_nodes',
        parentMessageId: 'M3',
      },
      { type: 'TOOL_CALL_ARGS', toolCallId: 'nodes1', delta: '{"search": "metadata"}' },
      { type: 'TOOL_CALL_END', toolCallId: 'nodes1' },
      { type: 'TOOL_CALL_END', toolCallId: 'canvas1' },
      { type: 'RUN_FINISHED', threadId: 'th', runId: 'r1', outcome: { type: 'success' } },
    ]
      .map((e) => `data: ${JSON.stringify(e)}\n\n`)
      .join('');
    const text = await read(coalesceAssistantTurnStream(new Response(raw)));
    const events = text
      .split('\n\n')
      .filter((f) => f.startsWith('data:'))
      .map((f) => JSON.parse(f.slice(5)) as Record<string, unknown>);

    const parents = events
      .filter((e) => e.type === 'TOOL_CALL_START')
      .map((e) => [e.toolCallId, e.parentMessageId]);
    expect(parents).toEqual([
      ['skills1', 'M1'],
      ['canvas1', 'M1'],
      ['nodes1', 'M1'],
    ]);
    // The browser call stays open for its answer; the server calls get placeholders.
    const placeholders = events
      .filter((e) => e.type === 'TOOL_CALL_RESULT')
      .map((e) => e.toolCallId);
    expect(placeholders.sort()).toEqual(['nodes1', 'skills1']);
    const finished = events.find((e) => e.type === 'RUN_FINISHED');
    expect(finished).not.toHaveProperty('outcome');
  });
});

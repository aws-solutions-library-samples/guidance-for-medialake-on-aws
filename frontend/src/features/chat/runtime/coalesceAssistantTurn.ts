/**
 * Keeps one assistant turn on one message id across the AG-UI event stream.
 *
 * ag-ui-strands names the assistant message twice when the model writes text and
 * then calls a tool in the same turn: the text arrives as `TEXT_MESSAGE_START
 * { messageId: A }`, but the following `TOOL_CALL_START` carries `parentMessageId:
 * B`, and `MESSAGES_SNAPSHOT` then lists A (the text) and B (the tool call) as two
 * assistant messages. assistant-ui follows the snapshot, so the thread ends with
 * two messages: the streamed one holding the tool call and the paused run's
 * interrupt, and an imported copy of the tool call with no interrupt at all. The
 * copy is last, approvals are answered against the last assistant message, and
 * every approval of a tool called after text failed with "no pending interrupts
 * on this thread" — the card did nothing.
 *
 * The fix rewrites the second id to the first: the tool call's parent becomes the
 * text message, and in each snapshot B's tool calls are folded into A. Applied per
 * run, so it only ever merges ids within one turn.
 *
 * A turn with no text splits the same way: each tool call gets its own parent id, so
 * `skills`, `canvas_get_pipeline` and `list_nodes` became three assistant messages,
 * each followed by its result. The continuation then sent the canvas answer with an
 * assistant message after it, and ag-ui-strands, which reads only the trailing tool
 * messages, never matched it to the parked call and refused the run with
 * PENDING_INTERRUPTS. So the first tool call's parent anchors a turn that has no text.
 */
import type { BaseEvent } from '@ag-ui/core';
import { createFrontendToolHold } from './frontendTools';

/** SSE frames end with a blank line (LF or CRLF line endings). */
const FRAME_END = /\r?\n\r?\n/;

interface SnapshotMessage {
  id?: string;
  role?: string;
  toolCalls?: unknown[];
  [key: string]: unknown;
}

/** A stateful per-run mapper; create a new one for every run. */
export function createAssistantTurnCoalescer(): (event: BaseEvent) => BaseEvent {
  // The assistant message of the current turn: its text message, or else its first
  // tool call's parent. A tool result ends the turn: what follows it is the model's
  // next message.
  let turnMessageId: string | undefined;
  const alias = new Map<string, string>();

  return (event) => {
    const e = event as BaseEvent & Record<string, unknown>;
    switch (e.type) {
      case 'RUN_STARTED':
        turnMessageId = undefined;
        alias.clear();
        return event;
      case 'TEXT_MESSAGE_START':
        turnMessageId = typeof e.messageId === 'string' ? e.messageId : undefined;
        return event;
      case 'TOOL_CALL_RESULT':
        turnMessageId = undefined;
        return event;
      case 'TOOL_CALL_START': {
        const parent = e.parentMessageId;
        if (typeof parent !== 'string') return event;
        if (!turnMessageId) {
          turnMessageId = parent;
          return event;
        }
        if (parent === turnMessageId) return event;
        alias.set(parent, turnMessageId);
        return { ...e, parentMessageId: turnMessageId } as BaseEvent;
      }
      case 'MESSAGES_SNAPSHOT': {
        if (alias.size === 0 || !Array.isArray(e.messages)) return event;
        const merged: SnapshotMessage[] = [];
        for (const message of e.messages as SnapshotMessage[]) {
          const target = message.id ? alias.get(message.id) : undefined;
          const into =
            target && message.role === 'assistant'
              ? merged.find((m) => m.id === target && m.role === 'assistant')
              : undefined;
          if (into) {
            into.toolCalls = [...(into.toolCalls ?? []), ...(message.toolCalls ?? [])];
          } else {
            merged.push({ ...message });
          }
        }
        return { ...e, messages: merged } as BaseEvent;
      }
      default:
        return event;
    }
  };
}

/** Rewrite one SSE frame if it is a single `data:` line of JSON; else pass it on. */
function rewriteFrame(
  frame: string,
  coalesce: (event: BaseEvent) => BaseEvent | BaseEvent[]
): string {
  if (!frame.startsWith('data:') || /[\r\n]/.test(frame)) return frame;
  let event: BaseEvent;
  try {
    event = JSON.parse(frame.slice(5)) as BaseEvent;
  } catch {
    return frame;
  }
  // The runtime's keepalive kept the connection open on
  // its way here; it carries nothing for the thread, so it goes no further.
  if (event.type === 'CUSTOM' && (event as { name?: string }).name === HEARTBEAT_EVENT) {
    return DROP;
  }
  const out = coalesce(event);
  if (out === event) return frame;
  // One event may become several (frontendTools' deferred placeholders); each is its own frame.
  return (Array.isArray(out) ? out : [out]).map((e) => `data: ${JSON.stringify(e)}`).join('\n\n');
}

/** The runtime's keepalive CUSTOM event name (heartbeat.py). */
export const HEARTBEAT_EVENT = 'medialake.heartbeat';
const DROP = '';

/**
 * The same response with its AG-UI events passed through a fresh coalescer.
 * Frames the coalescer leaves alone are forwarded byte-for-byte.
 */
export function coalesceAssistantTurnStream(response: Response): Response {
  if (!response.ok || !response.body) return response;
  const merge = createAssistantTurnCoalescer();
  // A run that parked on a browser-run tool stays open for its answer (frontendTools).
  const hold = createFrontendToolHold();
  const coalesce = (event: BaseEvent) => hold(merge(event));
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  let buffer = '';
  const transform = new TransformStream<Uint8Array, Uint8Array>({
    transform(chunk, controller) {
      buffer += decoder.decode(chunk, { stream: true });
      for (let match = FRAME_END.exec(buffer); match; match = FRAME_END.exec(buffer)) {
        const frame = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        const out = rewriteFrame(frame, coalesce);
        if (out !== DROP || frame === '') controller.enqueue(encoder.encode(out + match[0]));
      }
    },
    flush(controller) {
      buffer += decoder.decode();
      if (buffer) {
        const out = rewriteFrame(buffer, coalesce);
        if (out !== DROP) controller.enqueue(encoder.encode(out));
      }
    },
  });
  return new Response(response.body.pipeThrough(transform), {
    status: response.status,
    statusText: response.statusText,
    headers: response.headers,
  });
}

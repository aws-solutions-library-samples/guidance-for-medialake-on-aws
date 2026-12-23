/**
 * Turn grouping, at display time only.
 *
 * Stored history and a live stream both give SEVERAL assistant messages for one answer
 * (one per tool call: `loadAgUiHistory` writes one message per stored event, and a tool
 * result ends a model turn in `coalesceAssistantTurn`). The thread shows them as one
 * turn. Nothing here changes a message, an id, or what `threadHistory.ts` reads: it only
 * decides which messages share a turn and what the turn's summary line says.
 *
 * A turn is a run of consecutive assistant messages with no user message between them.
 */
import { summarizeSteps, type ToolPartState } from '../utils/steps';

export interface MessageStub {
  id: string;
  role: string;
}

export type Turn =
  | { kind: 'single'; index: number; id: string; role: string }
  | { kind: 'assistant'; indices: number[]; ids: string[] };

/** The id of the question a message's turn answers: the nearest user message before it. */
export function turnQuestionId(
  messages: readonly MessageStub[],
  messageId: string
): string | undefined {
  const at = messages.findIndex((m) => m.id === messageId);
  for (let i = at - 1; i >= 0; i -= 1) if (messages[i].role === 'user') return messages[i].id;
  return undefined;
}

export function groupTurns(messages: readonly MessageStub[]): Turn[] {
  const turns: Turn[] = [];
  messages.forEach((message, index) => {
    if (message.role !== 'assistant') {
      turns.push({ kind: 'single', index, id: message.id, role: message.role });
      return;
    }
    const last = turns[turns.length - 1];
    if (last?.kind === 'assistant') {
      last.indices.push(index);
      last.ids.push(message.id);
    } else {
      turns.push({ kind: 'assistant', indices: [index], ids: [message.id] });
    }
  });
  return turns;
}

// A useAuiState selector must return an equal value for an equal state (React #185),
// so the thread selects its shape as a string and parses it here.
const FIELD = '\u0001';
const ROW = '\u0002';

export function shapeSignature(messages: readonly MessageStub[] | undefined): string {
  return (messages ?? []).map((m) => `${m.id}${FIELD}${m.role}`).join(ROW);
}

export function parseShape(signature: string): MessageStub[] {
  if (!signature) return [];
  return signature.split(ROW).map((row) => {
    const [id, role] = row.split(FIELD);
    return { id, role };
  });
}

interface SummarizedMessage {
  content?: unknown;
  status?: { type?: string };
  metadata?: { timing?: { totalStreamTime?: unknown } };
}

export interface TurnSummary {
  steps: number;
  running: boolean;
  failed: number;
  /** Total streaming time of the turn's messages; null when the runtime reported none. */
  durationMs: number | null;
  /** The turn holds reasoning, shown as "Thought". */
  thought: boolean;
}

export function summarizeTurn(
  messages: readonly SummarizedMessage[],
  indices: readonly number[]
): TurnSummary {
  const tools: ToolPartState[] = [];
  let duration = 0;
  let timed = false;
  let thought = false;
  for (const index of indices) {
    const message = messages[index];
    if (!message) continue;
    if (Array.isArray(message.content)) {
      for (const part of message.content as ToolPartState[]) {
        if (part?.type === 'tool-call') tools.push(part);
        if (part?.type === 'reasoning') thought = true;
      }
    }
    const total = message.metadata?.timing?.totalStreamTime;
    if (typeof total === 'number' && Number.isFinite(total) && total >= 0) {
      duration += total;
      timed = true;
    }
  }
  const { count, running, failed } = summarizeSteps(tools);
  // A tool part has no status of its own in the thread state; the message does.
  const messageRunning = indices.some((i) => messages[i]?.status?.type === 'running');
  return {
    steps: count,
    running: running || messageRunning,
    failed,
    durationMs: timed ? duration : null,
    thought,
  };
}

export function summarySignature(summary: TurnSummary): string {
  return [
    summary.steps,
    summary.running ? 1 : 0,
    summary.failed,
    summary.durationMs ?? '',
    summary.thought ? 1 : 0,
  ].join('|');
}

export function parseSummary(signature: string): TurnSummary {
  const [steps, running, failed, duration, thought] = signature.split('|');
  return {
    steps: Number(steps),
    running: running === '1',
    failed: Number(failed),
    durationMs: duration === '' ? null : Number(duration),
    thought: thought === '1',
  };
}

/** Whole seconds, at least 1 once any time was measured. */
export function wholeSeconds(durationMs: number): number {
  return Math.max(1, Math.round(durationMs / 1000));
}

/**
 * Turn controller — decides, for each AG-UI request, which Fabric call starts
 * the turn.
 *
 * | AG-UI input                                   | Fabric call                                              |
 * |-----------------------------------------------|----------------------------------------------------------|
 * | a new user message, run not paused            | POST /agents/runs                                        |
 * | a new user message while the run is paused    | POST /agents/runs/{runId}/cancel, then POST /agents/runs |
 * | a resume entry for an answered approval       | POST /agents/actions/{id}/decision (when the card has    |
 * |                                               | not decided), then POST /agents/runs/{runId}/input       |
 * | a frontend tool's result (input ends on a     | POST /agents/runs with `continuation: true` and no input |
 * | `tool` message: the open canvas answered)     | (the run adds no user message)                           |
 *
 * Every call goes through the `api` client, never `fetch`; the transport opens
 * the stream the answer names. A refused model choice (MODEL_NOT_ALLOWED) is
 * resent once without it.
 */
import type { RunAgentInput } from '@ag-ui/core';
import { api } from '@/shared/api';
import { AgentsErrorCode } from '@/shared/api/agentsErrorCodes';
import { ErrorCode } from '@/shared/api/errorCodes';

export interface RunStreamDescriptor {
  runtimeUrl: string;
  qualifier: string;
}

export interface RunStart {
  runId: string;
  status: 'starting' | 'running' | 'awaiting-approval' | 'cancelled';
  stream?: RunStreamDescriptor;
  approvalActionId?: string;
  resolved?: { agentId?: string; agentVersion?: string; modelProfileId?: string };
  /** The W3C traceparent minted for this turn. */
  traceparent: string;
}

export interface RunFinishedOutcome {
  type: 'success' | 'interrupt' | 'error';
  interruptId?: string;
}

export interface ResumeEntry {
  interruptId: string;
  status: string;
  payload?: unknown;
}

interface Envelope<T> {
  data: T;
}

const hex = (bytes: number): string =>
  Array.from(crypto.getRandomValues(new Uint8Array(bytes)), (b) =>
    b.toString(16).padStart(2, '0')
  ).join('');

/** A fresh W3C traceparent: version 00, random trace and span ids, sampled. */
export function mintTraceparent(): string {
  return `00-${hex(16)}-${hex(8)}-01`;
}

function idempotencyKey(): string {
  return crypto.randomUUID();
}

/** A text part (the part envelope requires id, type, version and payload). */
export function textPart(text: string) {
  return { id: crypto.randomUUID(), type: 'text', version: '1.0.0', payload: { text } };
}

/**
 * Whether this input is the turn that carries a frontend tool's answer.
 *
 * The browser ran one of the canvas tools and appended its result as a `tool` message;
 * assistant-ui then starts the next run itself. That run must CONTINUE the conversation,
 * not repeat the user's last message as a new turn.
 */
export function endsOnToolResult(input: RunAgentInput): boolean {
  const last = input.messages[input.messages.length - 1] as { role?: string } | undefined;
  return last?.role === 'tool';
}

/** The text of the last user message in an AG-UI input. */
export function lastUserText(input: RunAgentInput): string {
  for (let i = input.messages.length - 1; i >= 0; i -= 1) {
    const message = input.messages[i] as { role?: string; content?: unknown };
    if (message.role !== 'user') continue;
    if (typeof message.content === 'string') return message.content;
    if (Array.isArray(message.content)) {
      return message.content
        .map((part) =>
          part && typeof part === 'object' && 'text' in part
            ? String((part as { text: unknown }).text)
            : ''
        )
        .join('');
    }
  }
  return '';
}

/** The error code of a failed `api` call (an `ApiError`), if any. */
function errorCode(error: unknown): string | undefined {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === 'string' ? code : undefined;
}

export interface TurnControllerOptions {
  sessionId: string;
  /** The user's model choice for this session, if any. */
  getModelProfileId?: () => string | undefined;
}

export interface TurnController {
  beginRun(input: RunAgentInput, signal?: AbortSignal): Promise<RunStart>;
  onRunFinished(runId: string, outcome: RunFinishedOutcome): void;
  /** The run the chat is on, and its open interrupt when paused. */
  readonly state: { runId?: string; openInterruptId?: string };
}

export function createTurnController({
  sessionId,
  getModelProfileId,
}: TurnControllerOptions): TurnController {
  const state: { runId?: string; openInterruptId?: string } = {};

  const post = <T>(url: string, body: unknown, signal?: AbortSignal, traceparent?: string) =>
    api.post<Envelope<T>>(url, body, {
      signal,
      headers: {
        'Idempotency-Key': idempotencyKey(),
        ...(traceparent ? { traceparent } : {}),
      },
    });

  async function startRun(
    text: string | null,
    traceparent: string,
    signal?: AbortSignal
  ): Promise<RunStart> {
    // The run needs its session on the server; this is a no-op once created.
    const { ensureServerSession } = await import('../api/sessionsClient');
    await ensureServerSession(sessionId);
    const modelProfileId = getModelProfileId?.();
    // `null` text is a continuation: the turn carries a frontend tool's answer.
    const turn = text === null ? { continuation: true } : { input: { parts: [textPart(text)] } };
    const body = {
      sessionId,
      ...turn,
      ...(modelProfileId ? { modelProfileId } : {}),
    };
    try {
      const { data } = await post<Omit<RunStart, 'traceparent'>>(
        'agents/runs',
        body,
        signal,
        traceparent
      );
      return { ...data, traceparent };
    } catch (error) {
      // A model the tenant or the agent no longer allows is resent once
      // without the choice, so the turn runs on the agent's default.
      if (modelProfileId && errorCode(error) === AgentsErrorCode.MODEL_NOT_ALLOWED) {
        const withoutModel = { sessionId: body.sessionId, ...turn };
        const { data } = await post<Omit<RunStart, 'traceparent'>>(
          'agents/runs',
          withoutModel,
          signal,
          traceparent
        );
        return { ...data, traceparent };
      }
      throw error;
    }
  }

  /**
   * Resume a paused run from an AG-UI resume entry. The cards set the payload:
   * `{ kind: 'approval' }` once the card has decided, or
   * `{ kind: 'message', text }` for an input answer. An entry the runtime
   * sends with status `cancelled` and no payload (the user moved on) is a
   * rejection.
   */
  async function resumeRun(
    runId: string,
    entry: ResumeEntry,
    traceparent: string,
    signal?: AbortSignal
  ) {
    const payload = (entry.payload ?? {}) as { kind?: string; text?: string; decision?: string };
    const toInput = async (body: unknown) => {
      const { data } = await post<Omit<RunStart, 'traceparent'>>(
        `agents/runs/${encodeURIComponent(runId)}/input`,
        body,
        signal,
        traceparent
      );
      return { ...data, traceparent };
    };

    if (payload.kind === 'message') {
      return toInput({ kind: 'message', parts: [textPart(String(payload.text ?? ''))] });
    }
    const undecided = payload.kind !== 'approval';
    if (undecided) {
      // A decision the card did not make: approved/rejected from a tool
      // approval, or cancelled because the user moved on.
      const decision =
        entry.status === 'approved' || payload.decision === 'approve' ? 'approve' : 'reject';
      try {
        await post(
          `agents/actions/${encodeURIComponent(entry.interruptId)}/decision`,
          { decision },
          signal
        );
      } catch (error) {
        // Already decided (the card, another tab, the interrupt page): resume anyway.
        if (errorCode(error) !== ErrorCode.CONFLICT) throw error;
      }
    }
    return toInput({ kind: 'approval', interruptId: entry.interruptId });
  }

  return {
    state,
    async beginRun(input, signal) {
      const traceparent = mintTraceparent();
      const resume = (input as RunAgentInput & { resume?: ResumeEntry[] }).resume ?? [];
      let start: RunStart;
      if (resume.length && state.runId) {
        start = await resumeRun(state.runId, resume[0], traceparent, signal);
      } else {
        // A new message while the run is paused cancels it first.
        if (state.runId && state.openInterruptId) {
          try {
            await post(`agents/runs/${encodeURIComponent(state.runId)}/cancel`, {}, signal);
          } catch (error) {
            if (errorCode(error) !== ErrorCode.CONFLICT) throw error;
          }
        }
        start = await startRun(
          endsOnToolResult(input) ? null : lastUserText(input),
          traceparent,
          signal
        );
      }
      state.runId = start.runId;
      state.openInterruptId =
        start.status === 'awaiting-approval' ? start.approvalActionId : undefined;
      return start;
    },
    onRunFinished(runId, outcome) {
      if (runId !== state.runId) return;
      state.openInterruptId = outcome.type === 'interrupt' ? outcome.interruptId : undefined;
    },
  };
}

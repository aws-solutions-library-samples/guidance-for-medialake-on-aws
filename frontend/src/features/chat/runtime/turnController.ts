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
 * | a Retry (input ends on the turn's question,   | POST /agents/runs with `continuation: true` and no input |
 * | `runConfig.mlRetry` set: `RETRY_KEY`)         | when the session holds the question; with the question   |
 * |                                               | as input when the server lacks it (see `startQuestion`) |
 *
 * Every call goes through the `api` client, never `fetch`; the transport opens
 * the stream the answer names. A refused model choice (MODEL_NOT_ALLOWED) is
 * resent once without it.
 */
import type { RunAgentInput } from '@ag-ui/core';
import { api } from '@/shared/api';
import { AgentsErrorCode } from '@/shared/api/agentsErrorCodes';
import { ErrorCode } from '@/shared/api/errorCodes';
import { logger } from '@/utils/logger';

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

/**
 * The `runConfig.custom` key a Retry sets (`RetryButton`), with a fresh token per press. The
 * AG-UI runtime puts it in the input's `forwardedProps.runConfig`, and keeps it as its last run
 * config, so a later run can carry the same token again: a token counts once, for the run it
 * was made for (`newRetryToken`), in whichever controller starts that run.
 */
export const RETRY_KEY = 'mlRetry';

/** Tokens made by a Retry press and not yet started. */
const pendingRetries = new Set<string>();

/** A token for one Retry press. */
export function newRetryToken(): string {
  const token = crypto.randomUUID();
  pendingRetries.add(token);
  return token;
}

/**
 * Takes the Retry token of an input that ends on the question it answers again: true once per
 * token. A token seen again (the runtime's kept run config) or never made here is no Retry.
 */
export function takeRetry(input: RunAgentInput): boolean {
  const runConfig = (input.forwardedProps as { runConfig?: Record<string, unknown> } | undefined)
    ?.runConfig;
  const token = runConfig?.[RETRY_KEY];
  const last = input.messages[input.messages.length - 1] as { role?: string } | undefined;
  if (typeof token !== 'string' || last?.role !== 'user') return false;
  return pendingRetries.delete(token);
}

/** The text of an AG-UI message's content (text parts joined). */
function contentText(content: unknown): string | undefined {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map((part) =>
        part && typeof part === 'object' && 'text' in part
          ? String((part as { text: unknown }).text)
          : ''
      )
      .join('');
  }
  return undefined;
}

/** The text of the last user message in an AG-UI input. */
export function lastUserText(input: RunAgentInput): string {
  for (let i = input.messages.length - 1; i >= 0; i -= 1) {
    const message = input.messages[i] as { role?: string; content?: unknown };
    if (message.role !== 'user') continue;
    const text = contentText(message.content);
    if (text !== undefined) return text;
  }
  return '';
}

const sameText = (a: string, b: string) => a.trim() === b.trim();

/**
 * How many times the thread asks this text: the number of copies the server must hold for the
 * question to be saved. A count, not a place or a compare of one text: the same text may be
 * sent twice on purpose, and an earlier question that never reached the server, or an edited
 * one, must not shift what this one needs.
 */
function timesAsked(input: RunAgentInput, text: string): number {
  return input.messages.filter((m) => {
    const message = m as { role?: string; content?: unknown };
    return message.role === 'user' && sameText(contentText(message.content) ?? '', text);
  }).length;
}

/**
 * The server keeps a text part inline up to 64 KiB and stores a larger one by reference, with
 * no text in the messages read (backend/src/agents/domain/sessions.py `MAX_INLINE_PART_BYTES`,
 * `_externalize_part`). It measures the UTF-8 bytes of the part's text (`_encode_payload`, a
 * `{text}` payload sizes by its text) and keeps the part by reference when that is strictly
 * more than the limit. The page sends the question as one `{text}` part, so it measures the same
 * string in the same unit with the same comparison: no margin is needed.
 */
const MAX_INLINE_PART_BYTES = 64 * 1024;

const textEncoder = new TextEncoder();

/** Whether the server keeps a question with this text by reference (no readable text). */
const keptByReference = (text: string) => textEncoder.encode(text).length > MAX_INLINE_PART_BYTES;

/**
 * What a Retry needs to know of the question it answers: its text, how many copies of that text
 * the thread asks for, and (for a question kept by reference, whose text a read never returns)
 * how many questions of that size the thread asks for, this one included; 0 for a small one.
 */
interface Question {
  text: string;
  copies: number;
  large: number;
}

function describeQuestion(input: RunAgentInput): Question {
  const text = lastUserText(input);
  const large = keptByReference(text)
    ? input.messages.filter((m) => {
        const message = m as { role?: string; content?: unknown };
        return message.role === 'user' && keptByReference(contentText(message.content) ?? '');
      }).length
    : 0;
  return { text, copies: timesAsked(input, text), large };
}

/** A question's identity for its mark and its lock. */
const questionKey = (sessionId: string, q: Question) =>
  q.large > 0 ? `${sessionId}#large#${q.large}` : `${sessionId}#${q.copies}#${q.text.trim()}`;

/**
 * Questions whose run request failed, as `<sessionId>#<times asked>#<text>`. A failed request does not prove the
 * server lacks the question: it saves it after it makes the run, so an answer lost on the way
 * back leaves it saved. A mark is made for what failed, never for what was accepted, and it
 * lives in the page only: after a reload nothing is marked, and saved questions are not
 * "unsent". shortcut: never pruned; one short string per failed question until the page reloads.
 */
const unsentQuestions = new Set<string>();

/** A question's start calls still out, so a second Retry of it (any controller) waits. */
const settling = new Map<string, Promise<unknown>>();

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
  /**
   * The person pressed Stop (FE-10, WF-01 path D): cancel the run on the server too. While
   * the start call is still out, the run it makes is cancelled as soon as its id is known.
   * Never throws: a 409 (the run had already ended) is expected, and any other failure is
   * logged and leaves the run to the server's own end.
   */
  stop(): Promise<void>;
  /** The run the chat is on, and its open interrupt when paused. */
  readonly state: { runId?: string; openInterruptId?: string };
}

/** The turn controller of each session that has a runtime, so Stop can reach it. */
const controllers = new Map<string, TurnController>();

/** Makes a session's controller reachable by `stopServerRun`; returns the undo. */
export function registerTurnController(sessionId: string, controller: TurnController) {
  controllers.set(sessionId, controller);
  return () => {
    if (controllers.get(sessionId) === controller) controllers.delete(sessionId);
  };
}

const stopListeners = new Set<(sessionId: string) => void>();

/** Called with the session id each time a Stop's cancel call has its answer; returns the undo. */
export function onRunStopped(listener: (sessionId: string) => void) {
  stopListeners.add(listener);
  return () => {
    stopListeners.delete(listener);
  };
}

/** Stop pressed in a session's composer: cancel its run on the server. No session, no call. */
export function stopServerRun(sessionId: string | null | undefined): Promise<void> {
  const controller = sessionId ? controllers.get(sessionId) : undefined;
  return controller ? controller.stop() : Promise.resolve();
}

export function createTurnController({
  sessionId,
  getModelProfileId,
}: TurnControllerOptions): TurnController {
  const state: { runId?: string; openInterruptId?: string } = {};
  // The newest start or resume call still out (its run id is not known yet), with its own
  // Stop flag. A Stop pressed during it cancels that call's run once the id is known.
  let pending: { stop: boolean } | null = null;
  // Counts begun calls, so only the newest one sets the chat's run.
  let calls = 0;

  const post = <T>(url: string, body: unknown, signal?: AbortSignal, traceparent?: string) =>
    api.post<Envelope<T>>(url, body, {
      signal,
      headers: {
        'Idempotency-Key': idempotencyKey(),
        ...(traceparent ? { traceparent } : {}),
      },
    });

  /**
   * Starts a question's turn. A Retry sends the question as input when the server lacks it,
   * and is a continuation when the server holds it:
   * - the conversation was not on the server when the Retry began (the first save failed):
   *   it lacks the question, no read needed;
   * - the question's run request failed earlier (marked): the saved messages are read once,
   *   and the question is sent only if the server holds fewer copies of its text than the
   *   thread asks for.
   *   A failed read sends nothing and throws, so the Retry shows the error and stays usable;
   * - any other Retry (the stream failed after a good start): a continuation.
   */
  async function startQuestion(
    question: Question & { retry: boolean },
    traceparent: string
  ): Promise<RunStart> {
    const key = questionKey(sessionId, question);
    const before = settling.get(key);
    const mine = (async () => {
      // Only a Retry waits: a new send never queues behind an older one.
      if (question.retry) await before?.catch(() => undefined);
      const { getChatState } = await import('../store/chatStore');
      const notOnServer = getChatState().localOnly[sessionId] !== undefined;
      let send: string | null = question.text;
      try {
        if (question.retry && !notOnServer) {
          send = null;
          if (unsentQuestions.has(key)) {
            await getChatState().actions.ensureSessionOnServer(sessionId);
            const { listServerMessages } = await import('../api/sessionsClient');
            const { messages } = await listServerMessages(sessionId, undefined, true);
            const users = messages.filter((m) => m.role === 'user');
            // A question kept by reference has no readable copy: it counts the saved messages
            // that are kept by reference. A small one counts copies of its text, and never an
            // unreadable message.
            const held =
              question.large > 0
                ? users.filter((m) => m.heldByReference).length
                : users.filter((m) => !m.heldByReference && sameText(m.content, question.text))
                    .length;
            if (held < (question.large > 0 ? question.large : question.copies)) {
              send = question.text;
            }
          }
        }
        const start = await startRun(send, traceparent);
        unsentQuestions.delete(key);
        return start;
      } catch (error) {
        unsentQuestions.add(key);
        throw error;
      }
    })();
    settling.set(key, mine);
    try {
      return await mine;
    } finally {
      if (settling.get(key) === mine) settling.delete(key);
    }
  }

  async function startRun(
    text: string | null,
    traceparent: string,
    signal?: AbortSignal
  ): Promise<RunStart> {
    // The run needs its session on the server; this is a no-op once created. A launch's new
    // conversation is made here, at its first send, with the title the store holds for it.
    const { getChatState } = await import('../store/chatStore');
    await getChatState().actions.ensureSessionOnServer(sessionId);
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

  /** Stop's cancel. A 409 means the run had already ended; anything else is only logged. */
  async function cancelForStop(runId: string) {
    try {
      await post(`agents/runs/${encodeURIComponent(runId)}/cancel`, {});
    } catch (error) {
      const code = errorCode(error);
      if (code === AgentsErrorCode.RUN_NOT_OPEN || code === ErrorCode.CONFLICT) return;
      logger.warn('[Chat] Stop could not cancel the run on the server', {
        sessionId,
        runId,
        code,
      });
    } finally {
      // The server has answered the cancel: a status read now sees how the run ended.
      // A listener that throws neither stops the others nor changes Stop's outcome.
      for (const listener of [...stopListeners]) {
        try {
          listener(sessionId);
        } catch (error) {
          logger.warn('[Chat] A Stop listener failed', { sessionId, error: String(error) });
        }
      }
    }
  }

  return {
    state,
    async beginRun(input, signal) {
      const traceparent = mintTraceparent();
      const resume = (input as RunAgentInput & { resume?: ResumeEntry[] }).resume ?? [];
      let start: RunStart;
      // This call's own Stop flag: a second send while this one is out keeps it.
      const call = { stop: false };
      pending = call;
      const mine = ++calls;
      try {
        if (resume.length && state.runId) {
          // Not tied to the abort signal either: a Stop during it must still reach the run.
          start = await resumeRun(state.runId, resume[0], traceparent);
        } else {
          const question = endsOnToolResult(input) ? null : describeQuestion(input);
          // A new message while the run is paused cancels it first.
          if (state.runId && state.openInterruptId) {
            try {
              await post(`agents/runs/${encodeURIComponent(state.runId)}/cancel`, {}, signal);
            } catch (error) {
              if (errorCode(error) !== ErrorCode.CONFLICT) {
                // The question was not sent: a Retry of it must find that out, like any
                // other failure before the start call.
                if (question) unsentQuestions.add(questionKey(sessionId, question));
                throw error;
              }
            }
          }
          // The start call is not tied to the abort signal: a Stop pressed while it is out
          // must still learn the run's id, so that run can be cancelled (no run is left
          // going on the server unseen).
          // A Retry is a continuation when the session already holds the question, so it
          // adds no second copy; when the server lacks it, the question is sent (see
          // `startQuestion`). The runtime reads the question from the input's last message.
          const retry = takeRetry(input);
          start = question
            ? await startQuestion({ ...question, retry }, traceparent)
            : await startRun(null, traceparent);
        }
      } finally {
        if (pending === call) pending = null;
      }
      // An older call that answers after a newer one began does not move the chat's run.
      const newest = mine === calls;
      if (newest) {
        state.runId = start.runId;
        state.openInterruptId =
          start.status === 'awaiting-approval' ? start.approvalActionId : undefined;
      }
      if (call.stop) await cancelForStop(start.runId);
      return start;
    },
    async stop() {
      if (pending) {
        pending.stop = true;
        return;
      }
      if (state.runId) await cancelForStop(state.runId);
    },
    onRunFinished(runId, outcome) {
      if (runId !== state.runId) return;
      state.openInterruptId = outcome.type === 'interrupt' ? outcome.interruptId : undefined;
    },
  };
}

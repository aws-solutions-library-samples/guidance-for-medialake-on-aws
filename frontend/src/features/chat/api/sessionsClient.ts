/**
 * Server-backed sessions and messages API client.
 *
 * Replaces localStorage persistence with real backend calls. Uses the unified
 * api convenience object (api.get<T> returns Promise<T> directly).
 */

import { api } from '@/shared/api';
import type { ChatMessage, ChatSession, ContentBlock } from '../types';

/**
 * A server time as epoch milliseconds. A missing or unreadable value becomes 0, which readers
 * take as "no time" (the store sorts it by `createdAt`, the launcher shows none), never NaN.
 */
function toTime(value: unknown): number {
  const ms = new Date(value as string).getTime();
  return Number.isFinite(ms) ? ms : 0;
}

interface SessionApiResponse {
  sessionId: string;
  agentId: string;
  title: string;
  status: string;
  messageCount: number;
  createdAt: string;
  updatedAt: string;
}

/** The Agent fields chat reads from AgentList. */
interface AgentListItem {
  id: string;
  displayName: string;
  status: string;
  systemManaged?: boolean;
}

export interface ResponseActionProposal {
  actionId: string;
  actionType: string;
  payload: Record<string, unknown>;
  summary: string;
  outcome?: 'pending' | 'applied' | 'dismissed' | 'failed';
}

let cachedInterfaceAgentId: string | null = null;

/**
 * The interface agent: the system-managed agent in the AgentList, which
 * PlatformSeeder writes. No fallback and no auto-create: without it chat
 * is unavailable, which is the truthful state (ISPEC "Interface-agent lookup").
 */
export async function getInterfaceAgentId(): Promise<string> {
  if (cachedInterfaceAgentId) return cachedInterfaceAgentId;
  const response = await api.get<{ data: { items: AgentListItem[] } }>('agents');
  const agent = (response.data?.items ?? []).find((a) => a.systemManaged === true);
  if (!agent) throw new Error('No interface agent available');
  cachedInterfaceAgentId = agent.id;
  return agent.id;
}

interface DataEnvelope<T> {
  data: T;
}

/**
 * Create a server-backed session.
 * agentId is required — always the interface agent.
 */
export async function createServerSession(
  agentId: string,
  title?: string,
  sessionId?: string
): Promise<ChatSession> {
  const response = await api.post<DataEnvelope<SessionApiResponse>>('agents/sessions', {
    agentId,
    title: title || '',
    sessionId,
  });
  const s = response.data;
  return {
    id: s.sessionId,
    title: s.title || 'New Conversation',
    createdAt: toTime(s.createdAt),
    updatedAt: toTime(s.updatedAt),
    messageCount: s.messageCount,
    agentId: s.agentId,
  };
}

/**
 * List sessions for the current user.
 */
export async function listServerSessions(agentId?: string): Promise<ChatSession[]> {
  const url = agentId ? `agents/sessions?agentId=${agentId}` : 'agents/sessions';
  const response =
    await api.get<DataEnvelope<SessionApiResponse[] | { items: SessionApiResponse[] }>>(url);
  const data = response.data;
  const sessions: SessionApiResponse[] = Array.isArray(data)
    ? data
    : data && 'items' in data
      ? (data as { items: SessionApiResponse[] }).items
      : [];
  return sessions.map((s) => ({
    id: s.sessionId,
    title: s.title || 'New Conversation',
    createdAt: toTime(s.createdAt),
    updatedAt: toTime(s.updatedAt),
    messageCount: s.messageCount,
    agentId: s.agentId,
  }));
}

/**
 * Get a single session.
 */
export async function getServerSession(sessionId: string): Promise<ChatSession> {
  const response = await api.get<DataEnvelope<SessionApiResponse>>(`agents/sessions/${sessionId}`);
  const s = response.data;
  return {
    id: s.sessionId,
    title: s.title || 'New Conversation',
    createdAt: toTime(s.createdAt),
    updatedAt: toTime(s.updatedAt),
    messageCount: s.messageCount,
    agentId: s.agentId,
  };
}

/**
 * Rename a session.
 */
export async function renameServerSession(sessionId: string, title: string): Promise<void> {
  await api.patch(`agents/sessions/${sessionId}`, { title });
}

/**
 * Delete a session (retains audit trail).
 */
export async function deleteServerSession(sessionId: string): Promise<void> {
  await api.delete(`agents/sessions/${sessionId}`);
}

/** One part, as the Message carries it. */
interface MessagePart {
  id: string;
  type: string;
  version: string;
  payload: Record<string, unknown>;
  /** A part over 64 KiB is stored by reference: no `payload`, only this. */
  payloadRef?: unknown;
}

/** Stored part types the restored transcript renders as parts. */
const RESTORED_PART_TYPES = new Set(['media.generated']);

/** Converse-style blocks for the transcript, from parts. */
export function partsToBlocks(parts: MessagePart[]): ContentBlock[] {
  const blocks: ContentBlock[] = [];
  for (const part of parts) {
    const p = part.payload ?? {};
    if (part.type === 'text' && typeof p.text === 'string') {
      blocks.push({ text: p.text });
    } else if (part.type === 'tool.call') {
      blocks.push({
        toolUse: {
          toolUseId: String(p.toolCallId ?? ''),
          name: String(p.gatewayToolName ?? p.toolId ?? ''),
          input: (p.arguments as Record<string, unknown>) ?? {},
        },
      } as ContentBlock);
    } else if (part.type === 'tool.result') {
      const content = typeof p.content === 'string' ? p.content : JSON.stringify(p.content ?? '');
      blocks.push({
        toolResult: {
          toolUseId: String(p.toolCallId ?? ''),
          status: p.status === 'error' ? 'error' : 'success',
          content: [{ text: content }],
        },
      } as ContentBlock);
    }
    // Other part types render from the live stream; history keeps text and tools.
  }
  return blocks;
}

/**
 * A session's messages (GET agents/sessions/{id}/messages), oldest first, with
 * each message built from its parts.
 */
export async function listServerMessages(
  sessionId: string,
  cursor?: string,
  /** Skip the global error side-effects where a 404 is expected (a new session). */
  suppressGlobalError = false
): Promise<{ messages: ChatMessage[]; nextCursor: string | null }> {
  const params = new URLSearchParams();
  if (cursor) params.set('cursor', cursor);
  const query = params.toString();
  const url = `agents/sessions/${encodeURIComponent(sessionId)}/messages${query ? `?${query}` : ''}`;

  interface MessageListResponse {
    data: {
      items: Array<{
        sequence: number;
        role: string;
        parts: MessagePart[];
        runId?: string | null;
        createdAt: string;
      }>;
      pagination: { nextCursor?: string | null; hasMore: boolean };
    };
  }

  const response = await api.get<MessageListResponse>(url, { suppressGlobalError });
  const messages: ChatMessage[] = (response.data?.items ?? []).map((m) => {
    const blocks = partsToBlocks(m.parts ?? []);
    const renderParts = (m.parts ?? []).filter((p) => RESTORED_PART_TYPES.has(p.type));
    const heldByReference =
      m.role === 'user' &&
      (m.parts ?? []).some(
        (p) =>
          p.type === 'text' &&
          p.payloadRef != null &&
          typeof (p.payload as { text?: unknown } | undefined)?.text !== 'string'
      );
    return {
      ...(renderParts.length > 0 ? { renderParts } : {}),
      ...(heldByReference ? { heldByReference } : {}),
      id: `${sessionId}:${m.sequence}`,
      role: (m.role === 'tool' ? 'assistant' : m.role || 'assistant') as ChatMessage['role'],
      blocks,
      content: blocks
        .map((b) => b.text ?? '')
        .join(' ')
        .trim(),
      timestamp: new Date(m.createdAt).getTime(),
    };
  });

  return { messages, nextCursor: response.data?.pagination?.nextCursor ?? null };
}

/** An AG-UI message, in the subset `fromAgUiMessages` reads. */
export type AgUiHistoryMessage =
  | {
      id: string;
      role: 'user' | 'assistant';
      content: string;
      /** Stored parts the thread renders as `ml.part` data parts. */
      mlParts?: MessagePart[];
    }
  | {
      id: string;
      role: 'assistant';
      content?: string;
      mlParts?: MessagePart[];
      toolCalls: Array<{
        id: string;
        type: 'function';
        function: { name: string; arguments: string };
      }>;
    }
  | { id: string; role: 'tool'; toolCallId: string; content: string };

/** The tool result's payload as one string, which is what AG-UI's ToolMessage takes. */
function toolResultToString(result: NonNullable<ContentBlock['toolResult']>): string {
  const parts = (result.content ?? []).map((c) =>
    typeof c.text === 'string' ? c.text : c.json !== undefined ? JSON.stringify(c.json) : ''
  );
  const joined = parts.filter(Boolean).join('\n');
  // Never empty: an empty ToolMessage content would make the restored turn look like
  // a tool that returned nothing, which is a different fact from "we have no detail".
  return joined || JSON.stringify(result);
}

/**
 * Load a session's history as AG-UI messages for the runtime's history adapter.
 *
 * **Expands Converse content blocks into AG-UI messages** rather than flattening
 * them to prose. That is what restores the transcript: `fromAgUiMessages` turns
 * `toolCalls` and `role: 'tool'` messages into assistant-ui tool-call parts. Stored
 * `media.generated` parts ride along as `mlParts`, which `loadSessionHistory`
 * turns into the same `ml.part` data parts the live stream produces, so
 * a reloaded session shows its generated media instead of only the prose.
 *
 * The mapping follows Converse, where a tool RESULT arrives on a **user** message:
 *
 * | Stored block | AG-UI message |
 * |---|---|
 * | `text` | `content` on a user/assistant message |
 * | `toolUse` | `toolCalls[]` on an assistant message |
 * | `toolResult` | a separate `{ role: 'tool', toolCallId }` message |
 *
 * Ordering is preserved because assistant-ui pairs a tool call with its result by
 * `toolCallId`, and the tool message is emitted immediately after the message that
 * carried the result block.
 */
export async function loadAgUiHistory(sessionId: string): Promise<AgUiHistoryMessage[]> {
  // A session this tab is still creating has no history yet: wait for the create rather
  // than ask for messages the server would answer with a 404 (every new conversation
  // did, on a test deployment). A failed create is the run's problem to report, not the history's.
  const creating = sessionBySessionId.get(sessionId);
  if (creating) await creating.catch(() => undefined);
  // A 404 here is still possible (a session created in another tab, not yet visible),
  // and the caller treats NOT_FOUND as empty history — so it does not surface as a
  // global API error in the console.
  const { messages } = await listServerMessages(sessionId, undefined, true);

  const out: AgUiHistoryMessage[] = [];
  for (const m of messages) {
    const blocks = m.blocks ?? [];
    const role: 'user' | 'assistant' = m.role === 'assistant' ? 'assistant' : 'user';
    const mlParts = role === 'assistant' ? (m.renderParts ?? []) : [];

    // No blocks (an older deployment, or a create_event-written event): fall back to
    // prose, preserving the previous behaviour rather than losing the turn.
    if (blocks.length === 0) {
      if (mlParts.length > 0) out.push({ id: m.id, role: 'assistant', content: '', mlParts });
      else if ((m.content || '').trim()) out.push({ id: m.id, role, content: m.content });
      continue;
    }

    const text = blocks
      .map((b) => b.text ?? '')
      .join(' ')
      .trim();
    const toolUses = blocks.flatMap((b) => (b.toolUse ? [b.toolUse] : []));
    const toolResults = blocks.flatMap((b) => (b.toolResult ? [b.toolResult] : []));

    if (toolUses.length > 0) {
      out.push({
        id: m.id,
        role: 'assistant',
        ...(text ? { content: text } : {}),
        ...(mlParts.length > 0 ? { mlParts } : {}),
        toolCalls: toolUses.map((u) => ({
          id: u.toolUseId,
          type: 'function' as const,
          // AG-UI carries arguments as a JSON string.
          function: { name: u.name, arguments: JSON.stringify(u.input ?? {}) },
        })),
      });
    } else if (text || mlParts.length > 0) {
      out.push({ id: m.id, role, content: text, ...(mlParts.length > 0 ? { mlParts } : {}) });
    }

    // Emitted after the carrying message so the call/result pair stays adjacent.
    toolResults.forEach((result, index) => {
      out.push({
        id: `${m.id}-tool-${index}`,
        role: 'tool',
        toolCallId: result.toolUseId,
        content: toolResultToString(result),
      });
    });
  }
  return out;
}

// ---------------------------------------------------------------------------
// Session creation as a barrier a run can wait on
// ---------------------------------------------------------------------------
//
// `POST /agents/{id}/invoke` does two things: it writes the session registration the
// runtime container requires, and it creates the INVOCATION record that turn's cost
// and outcome are written to. It used to be called once per session - memoised, and
// started early from the store and the runtime mount - so:
//
// * every turn after the first completed into the FIRST turn's record, overwriting its
//   tokens and cost: a session's history showed one run, priced as whichever turn
//   happened to finish last;
// * merely opening or reloading a conversation minted a record that no turn ever
//   completed, which sat at "in progress" with no cost for good.
//
// Now the session row is created once, and each run registers its own invocation just
// before it is POSTed, passing the id to the container in the run payload (which the
// container reads first). Nothing is registered until a message is actually sent.

/** In-flight (or settled) server-session creation per session id. */
const sessionBySessionId = new Map<string, Promise<void>>();

/**
 * Create the server session at most once, and hand back something a run can
 * await. POST /agents/runs needs the session, so the turn controller awaits the
 * same promise the store starts when the user opens a new chat. A failed
 * attempt is evicted, so a later run retries; a conflict (the session already
 * exists, from another tab) counts as done.
 */
export function ensureServerSession(sessionId: string, title?: string): Promise<void> {
  const existing = sessionBySessionId.get(sessionId);
  if (existing) return existing;
  const attempt = (async () => {
    const agentId = await getInterfaceAgentId();
    try {
      await createServerSession(agentId, title, sessionId);
    } catch (error) {
      const status = (error as { status?: number } | null)?.status;
      if (status !== 409) throw error;
    }
  })();
  sessionBySessionId.set(sessionId, attempt);
  attempt.catch(() => sessionBySessionId.delete(sessionId));
  return attempt;
}

/** Forget a session's creation state (used when a session is deleted). */
export function forgetServerSession(sessionId: string): void {
  sessionBySessionId.delete(sessionId);
}

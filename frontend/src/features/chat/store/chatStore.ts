/**
 * Chat Store — server-backed session persistence.
 *
 * The store manages local UI state. Server sync happens through the sessions
 * API client (loadSessions/loadSessionMessages). localStorage persistence is
 * limited to the panel open state and active session pointer.
 */

import { useMemo } from 'react';
import { create } from 'zustand';
import { persist, subscribeWithSelector } from 'zustand/middleware';
import { logger } from '@/utils/logger';
import { i18n } from '@/i18n';
import { getAuthSession, subscribeToAuthSession } from '@/features/auth/store/authStore';

import type {
  ChatMessage,
  ChatSession,
  ChatState,
  ChatActions,
  ResponseActionProposal,
  ResponseActionOutcome,
  ToolStepEvent,
} from '../types';
import { withoutSuperseded } from '../actionPolicy';
import { derivePreview } from '../utils/sessionMeta';
import { dropRunContext, stageRunContext } from './runContext';

// Generate unique ID (client-side temporary until server assigns real IDs)
const generateId = () => crypto.randomUUID();

/**
 * The server create each local session started, by id, so a caller that must not act before
 * the server has the session (the prompt dock opening the panel) can wait for that create.
 */
const serverCreates = new Map<string, Promise<void>>();
/**
 * The sessions this page created whose server create has not failed. A list read that raced the
 * create may not know one yet, even when its answer comes after the create succeeded.
 */
const creating = new Set<string>();

// Per-session message cache — survives session switching within the same page lifecycle
const sessionMessageCache = new Map<string, ChatMessage[]>();

/**
 * Bumped when the signed-in user or the tenant changes. A list call started before the change
 * carries the old number and its answer, or its failure, is dropped: it belongs to the old
 * tenant or the old user.
 */
let identityEpoch = 0;

/** The current count, for a caller that holds work across an await and must drop it after a change. */
export const getIdentityEpoch = () => identityEpoch;

/** A new, empty conversation record with a fresh id (not yet known to any server). */
function buildSession(title?: string): ChatSession {
  return {
    id: generateId(),
    title: title || i18n.t('chat:SESSIONS.DEFAULT_TITLE'),
    createdAt: Date.now(),
    updatedAt: Date.now(),
    messageCount: 0,
    // No explicit title was supplied, so the placeholder may later be
    // replaced by one derived from the first user message.
    titleIsPlaceholder: !title,
  };
}

const useChatStore = create<ChatState & { actions: ChatActions }>()(
  subscribeWithSelector(
    persist(
      (set, get) => ({
        // Initial state
        isOpen: false,
        chatViewVisible: false,
        sessions: [],
        activeSessionId: null,
        messages: [],
        isLoading: false,
        inputValue: '',
        error: null,
        toolSteps: [],
        pendingActions: [],
        sessionsLoaded: false,
        unreadSessionIds: [],
        pendingPrompt: null,
        launchSpaceId: null,
        launchEmptyId: null,
        localOnly: {},
        sendAttempted: [],
        reloadDraft: false,

        actions: {
          markLaunch: (spaceId) => set({ launchSpaceId: spaceId }),
          clearLaunch: () => set({ launchSpaceId: null }),
          noteSent: (sessionId) =>
            set((state) => ({
              ...(state.launchEmptyId === sessionId ? { launchEmptyId: null } : {}),
              ...(state.localOnly[sessionId] !== undefined &&
              !state.sendAttempted.includes(sessionId)
                ? { sendAttempted: [...state.sendAttempted, sessionId] }
                : {}),
            })),

          openLaunchConversation: () => {
            const { launchEmptyId, sessions, activeSessionId, actions } = get();
            set({ launchSpaceId: null, reloadDraft: false });
            // The conversation an earlier launch made, while nothing was sent in it: the store
            // sets `messageCount` the moment a run starts (see `updateSessionMeta`). The list's
            // count is not trusted, so "empty" is only this local fact.
            const reusable = launchEmptyId
              ? sessions.find((s) => s.id === launchEmptyId && s.messageCount === 0)
              : undefined;
            if (reusable) {
              if (reusable.id !== activeSessionId) actions.selectSession(reusable.id);
              return reusable.id;
            }
            // Made in the page only: the server hears of it at the first send
            // (`ensureSessionOnServer`), so a press nobody follows leaves no row behind.
            const fresh = buildSession();
            set((state) => ({
              sessions: [fresh, ...state.sessions],
              activeSessionId: fresh.id,
              messages: [],
              toolSteps: [],
              pendingActions: [],
              launchEmptyId: fresh.id,
              localOnly: { ...state.localOnly, [fresh.id]: fresh.title },
            }));
            return fresh.id;
          },

          ensureSessionOnServer: async (sessionId) => {
            const { ensureServerSession } = await import('../api/sessionsClient');
            const title = get().localOnly[sessionId];
            if (title === undefined) {
              await ensureServerSession(sessionId);
              return;
            }
            // Kept for the list read, which may not know it yet; a failed create keeps it local.
            creating.add(sessionId);
            try {
              await ensureServerSession(sessionId, title);
            } catch (err) {
              creating.delete(sessionId);
              throw err;
            }
            set((state) => {
              return {
                localOnly: Object.fromEntries(
                  Object.entries(state.localOnly).filter(([id]) => id !== sessionId)
                ),
              };
            });
          },

          openChat: () => set({ isOpen: true }),
          closeChat: () => set({ isOpen: false, chatViewVisible: false }),
          toggleChat: () => set((state) => ({ isOpen: !state.isOpen })),
          setChatViewVisible: (visible: boolean) => set({ chatViewVisible: visible }),

          createSession: (title) => {
            const newSession = buildSession(title);
            const sessionId = newSession.id;
            const defaultTitle = newSession.title;
            set((state) => ({
              sessions: [newSession, ...state.sessions],
              activeSessionId: sessionId,
              messages: [],
              toolSteps: [],
              pendingActions: [],
              launchSpaceId: null,
              reloadDraft: false,
            }));

            // Start creating the session on the server up front, so it is usually
            // there before the user has finished typing. The first run awaits the
            // same memoised promise (`ensureServerSession`), so this only starts it.
            const created = import('../api/sessionsClient').then(({ ensureServerSession }) =>
              ensureServerSession(sessionId, title || defaultTitle)
            );
            serverCreates.set(sessionId, created);
            creating.add(sessionId);
            created.catch((err) => {
              creating.delete(sessionId);
              logger.warn('[Chat] Server session create failed:', err);
            });

            return sessionId;
          },

          startConversation: async (text, options = {}) => {
            const prompt = text.trim();
            if (!prompt) return false;
            const epoch = identityEpoch;
            const sessionId = get().actions.createSession();
            stageRunContext(sessionId, options);
            set({ pendingPrompt: { sessionId, text: prompt } });
            try {
              // Wait for the create `createSession` started, rather than issue another.
              await serverCreates.get(sessionId);
            } catch (err) {
              logger.warn('[Chat] Could not start a conversation from the prompt dock', {
                error: err instanceof Error ? err.message : String(err),
              });
              dropRunContext(sessionId);
              if (epoch !== identityEpoch) return false;
              set((state) => ({
                pendingPrompt:
                  state.pendingPrompt?.sessionId === sessionId ? null : state.pendingPrompt,
              }));
              return false;
            }
            // The identity changed while the create ran: the prompt belongs to the old one, and
            // the reset already emptied it. Open nothing.
            if (epoch !== identityEpoch) {
              dropRunContext(sessionId);
              return false;
            }
            set({ isOpen: true });
            return true;
          },

          takePendingPrompt: (sessionId) => {
            const pending = get().pendingPrompt;
            if (!pending || pending.sessionId !== sessionId) return null;
            set({ pendingPrompt: null });
            return pending.text;
          },

          selectSession: (sessionId) => {
            // Switching mid-stream is allowed: each session owns its own runtime
            // and message repository (see SessionRuntimeHost), so a run that is
            // still streaming keeps writing into its own transcript and raises
            // its own completion notification.
            //
            // This used to bail out when `isLoading` was set, to stop sessions
            // writing over each other. That flag stopped being written when the
            // transcript moved to the AG-UI runtime, so the guard silently became
            // a no-op and the cross-contamination it prevented came back. Fixed
            // properly by isolating the runtimes rather than blocking the switch.
            const currentState = get();

            // Save current messages to a per-session cache before switching
            if (currentState.activeSessionId && currentState.messages.length > 0) {
              sessionMessageCache.set(currentState.activeSessionId, currentState.messages);
            }

            // Restore cached messages for the target session (instant)
            const cached = sessionMessageCache.get(sessionId) || [];

            set({
              activeSessionId: sessionId,
              messages: cached,
              toolSteps: [],
              pendingActions: [],
              // An explicit choice of conversation (a row, the toast's View) beats a launch.
              launchSpaceId: null,
              reloadDraft: false,
              // Viewing a session clears its completed-turn indicator.
              unreadSessionIds: get().unreadSessionIds.filter((id) => id !== sessionId),
            });

            // Also fetch from server (updates cache)
            get().actions.loadSessionMessages(sessionId);
          },

          // No active session, nothing of it left on screen. The session itself stays on the
          // server; used when the tenant changes and the old tenant's session no longer applies.
          clearActiveSession: () => {
            sessionMessageCache.clear();
            set({
              activeSessionId: null,
              messages: [],
              toolSteps: [],
              pendingActions: [],
              pendingPrompt: null,
              error: null,
            });
          },

          deleteSession: (sessionId) => {
            // Capture the session for restore-on-failure before removing it
            const removedSession = get().sessions.find((s) => s.id === sessionId);
            // Kept in this page only: the server has no such conversation to delete.
            const wasLocalOnly = get().localOnly[sessionId] !== undefined;
            set((state) => {
              const newSessions = state.sessions.filter((s) => s.id !== sessionId);
              const newActiveId =
                state.activeSessionId === sessionId
                  ? // The next conversation to show is one the lists show, not a hidden draft.
                    (newSessions.find((s) => state.localOnly[s.id] === undefined)?.id ?? null)
                  : state.activeSessionId;
              return {
                sessions: newSessions,
                activeSessionId: newActiveId,
                messages: state.activeSessionId === sessionId ? [] : state.messages,
                toolSteps: [],
                pendingActions: [],
                localOnly: Object.fromEntries(
                  Object.entries(state.localOnly).filter(([id]) => id !== sessionId)
                ),
                launchEmptyId: state.launchEmptyId === sessionId ? null : state.launchEmptyId,
              };
            });
            sessionMessageCache.delete(sessionId);
            if (wasLocalOnly) {
              creating.delete(sessionId);
              return;
            }
            // Delete on server — restore the session locally if it fails
            const epoch = identityEpoch;
            import('../api/sessionsClient').then(({ deleteServerSession }) => {
              deleteServerSession(sessionId).catch(() => {
                // A failure that arrives after the identity changed is the old one's: restore nothing.
                if (removedSession && epoch === identityEpoch) {
                  set((state) => ({
                    sessions: [...state.sessions, removedSession].sort(
                      (a, b) => (b.updatedAt || b.createdAt) - (a.updatedAt || a.createdAt)
                    ),
                    error: i18n.t('chat:ERRORS.DELETE_FAILED'),
                  }));
                }
              });
            });
          },

          updateSessionMeta: (sessionId, meta) =>
            set((state) => ({
              // A run started in it (its user message is counted): no longer an empty launch chat.
              launchEmptyId:
                state.launchEmptyId === sessionId && (meta.messageCount ?? 0) > 0
                  ? null
                  : state.launchEmptyId,
              sessions: state.sessions.map((s) =>
                s.id === sessionId
                  ? {
                      ...s,
                      ...(meta.preview !== undefined ? { preview: meta.preview } : {}),
                      ...(meta.messageCount !== undefined
                        ? { messageCount: Math.max(meta.messageCount, s.messageCount) }
                        : {}),
                    }
                  : s
              ),
            })),

          renameSession: (sessionId, title) => {
            // Capture the previous title for revert-on-failure
            const previousTitle = get().sessions.find((s) => s.id === sessionId)?.title;
            set((state) => ({
              sessions: state.sessions.map((s) =>
                s.id === sessionId
                  ? { ...s, title, updatedAt: Date.now(), titleIsPlaceholder: false }
                  : s
              ),
            }));
            // Not on the server yet: the new title is the one its first create carries.
            if (get().localOnly[sessionId] !== undefined) {
              set((state) => ({ localOnly: { ...state.localOnly, [sessionId]: title } }));
              return;
            }
            // Rename on server — revert the title locally if it fails
            const epoch = identityEpoch;
            import('../api/sessionsClient').then(({ renameServerSession }) => {
              renameServerSession(sessionId, title).catch((err) => {
                // Was silently swallowed, which hid the reason a derived title
                // never persisted across a reload.
                logger.error('[Chat] Failed to rename session on server', {
                  sessionId,
                  title,
                  status: (err as { status?: number })?.status,
                  code: (err as { code?: string })?.code,
                  message: (err as Error)?.message,
                });
                if (previousTitle !== undefined && epoch === identityEpoch) {
                  set((state) => ({
                    sessions: state.sessions.map((s) =>
                      s.id === sessionId ? { ...s, title: previousTitle } : s
                    ),
                    error: i18n.t('chat:ERRORS.RENAME_FAILED'),
                  }));
                }
              });
            });
          },

          addMessage: (message) =>
            set((state) => {
              // No open chat (the identity changed and the reset closed it): nowhere to put it.
              if (!state.activeSessionId) return state;
              const newMessage: ChatMessage = {
                ...message,
                id: generateId(),
                timestamp: Date.now(),
              };
              const newMessages = [...state.messages, newMessage];

              // Update per-session cache
              if (state.activeSessionId) {
                sessionMessageCache.set(state.activeSessionId, newMessages);
              }

              // Update session preview and count
              const sessions = state.sessions.map((s) =>
                s.id === state.activeSessionId
                  ? {
                      ...s,
                      updatedAt: Date.now(),
                      preview: message.role === 'user' ? message.content.slice(0, 100) : s.preview,
                      messageCount: s.messageCount + 1,
                    }
                  : s
              );

              return { messages: newMessages, sessions };
            }),

          setMessages: (messages) => set({ messages }),

          appendAssistantDelta: (text) =>
            set((state) => {
              const messages = [...state.messages];
              const last = messages[messages.length - 1];
              if (last && last.role === 'assistant') {
                messages[messages.length - 1] = { ...last, content: last.content + text };
              } else {
                messages.push({
                  id: generateId(),
                  role: 'assistant',
                  content: text,
                  timestamp: Date.now(),
                });
              }
              // Keep cache in sync for the active session
              if (state.activeSessionId) {
                sessionMessageCache.set(state.activeSessionId, messages);
              }
              return { messages };
            }),

          addToolStep: (step: ToolStepEvent) =>
            set((state) => {
              const existing = state.toolSteps.findIndex((s) => s.toolUseId === step.toolUseId);
              if (existing >= 0) {
                const updated = [...state.toolSteps];
                updated[existing] = step;
                return { toolSteps: updated };
              }
              return { toolSteps: [...state.toolSteps, step] };
            }),

          clearToolSteps: () => set({ toolSteps: [] }),

          addResponseAction: (action: ResponseActionProposal) =>
            set((state) => ({
              // A refined proposal replaces the one it overtakes instead of
              // stacking beneath it — see actionPolicy.supersedes for which
              // pairs collapse and, more importantly, which never do.
              pendingActions: [...withoutSuperseded(state.pendingActions, action), action],
            })),

          updateActionOutcome: (actionId: string, outcome: ResponseActionOutcome) =>
            set((state) => ({
              pendingActions: state.pendingActions.map((a) =>
                a.actionId === actionId ? { ...a, outcome } : a
              ),
            })),

          clearPendingActions: () => set({ pendingActions: [] }),

          setLoading: (loading) => set({ isLoading: loading }),

          setInputValue: (value) => set({ inputValue: value }),

          setError: (error) => set({ error }),

          clearError: () => set({ error: null }),

          sendMessage: async (content) => {
            const { actions, activeSessionId } = get();
            if (!activeSessionId) {
              actions.createSession();
            }
            actions.addMessage({ role: 'user', content });
            actions.setInputValue('');
          },

          setSessions: (sessions: ChatSession[]) => set({ sessions }),

          setSessionsLoaded: (loaded: boolean) => set({ sessionsLoaded: loaded }),

          markSessionUnread: (sessionId: string) =>
            set((state) => {
              // Bump updatedAt + re-sort so the just-completed session jumps to
              // the top of the newest-first list, next to its unread dot.
              const now = Date.now();
              const sessions = state.sessions
                .map((s) => (s.id === sessionId ? { ...s, updatedAt: now } : s))
                .sort((a, b) => (b.updatedAt || b.createdAt) - (a.updatedAt || a.createdAt));
              return {
                sessions,
                unreadSessionIds: state.unreadSessionIds.includes(sessionId)
                  ? state.unreadSessionIds
                  : [...state.unreadSessionIds, sessionId],
              };
            }),

          clearSessionUnread: (sessionId: string) =>
            set((state) =>
              state.unreadSessionIds.includes(sessionId)
                ? { unreadSessionIds: state.unreadSessionIds.filter((id) => id !== sessionId) }
                : state
            ),

          loadSessions: async () => {
            const epoch = identityEpoch;
            try {
              const { listServerSessions } = await import('../api/sessionsClient');
              const fetched = await listServerSessions();
              if (epoch !== identityEpoch) return;
              // The list endpoint's message_count is frequently stale (0) — the
              // authoritative count comes from Memory via loadSessionMessages.
              // Preserve the highest count we've already learned for each session
              // so the sidebar doesn't visibly flash to 0 and back on refresh.
              const prevById = new Map(get().sessions.map((s) => [s.id, s]));
              const normalized = fetched.map((s) => {
                const known = prevById.get(s.id);
                return known && known.messageCount > s.messageCount
                  ? { ...s, messageCount: known.messageCount }
                  : s;
              });
              // Newest-first, so a session with a just-completed turn (its
              // updatedAt bumped) and its refreshed count surface at the top
              // instead of being buried under older/empty conversations.
              // A conversation the prompt dock just started is kept even if the list read
              // raced its create: dropping it would switch the panel away from the prompt.
              const pendingId = get().pendingPrompt?.sessionId;
              const pendingLocal =
                pendingId && !normalized.some((s) => s.id === pendingId)
                  ? get().sessions.find((s) => s.id === pendingId)
                  : undefined;
              if (pendingLocal) normalized.push(pendingLocal);
              // The same for any conversation this page created whose create has not failed: a
              // read that raced the create may not list it yet, even when it answers later, and
              // dropping it would move the panel off it (a launch's new conversation included).
              for (const local of get().sessions) {
                const kept = creating.has(local.id) || get().localOnly[local.id] !== undefined;
                if (kept && !normalized.some((s) => s.id === local.id)) {
                  normalized.push(local);
                }
              }
              const sessions = [...normalized].sort(
                (a, b) => (b.updatedAt || b.createdAt) - (a.updatedAt || a.createdAt)
              );

              // NOTE: unread flagging is driven by the live `thread.runEnd` event
              // (see ChatRunNotifier), which fires precisely when the AGENT
              // finishes a turn. We intentionally do NOT infer unread from the
              // session list here: the only reliable list signal is updatedAt,
              // and that bumps on the USER's own send too — inferring from it
              // marked a session unread the instant you sent, before the agent
              // replied. message_count would be the correct signal but the server
              // does not maintain it (stays 0). So loadSessions refreshes the
              // list + counts and prunes stale unread ids; it never adds new ones.
              const state = get();

              // Prune any unread id that no longer corresponds to a fetched
              // session (deleted or gone) so the badge count and row dots stay in
              // sync — a stale id would inflate the badge with no row to render a
              // dot on. Flagging itself is event-driven (thread.runEnd).
              const validIds = new Set(sessions.map((s) => s.id));
              const unread = state.unreadSessionIds.filter((id) => validIds.has(id));
              set({ sessions, sessionsLoaded: true, unreadSessionIds: unread });

              // If there's an active session, load its messages from AgentCore Memory
              const activeId = get().activeSessionId;
              if (activeId && sessions.some((s) => s.id === activeId)) {
                get().actions.loadSessionMessages(activeId);
              }
            } catch {
              // Fallback: keep local state
              if (epoch === identityEpoch) set({ sessionsLoaded: true });
            }
          },

          loadSessionMessages: async (sessionId) => {
            // Kept in this page only: the server has nothing to read, and would answer 404.
            if (get().localOnly[sessionId] !== undefined) return;
            const epoch = identityEpoch;
            try {
              const { listServerMessages } = await import('../api/sessionsClient');
              const { messages } = await listServerMessages(sessionId);
              // The identity changed while this ran: the answer is the old tenant's or user's.
              if (epoch !== identityEpoch) return;
              // Update cache and state
              sessionMessageCache.set(sessionId, messages);
              // Only set if still on the same session
              if (get().activeSessionId === sessionId) {
                set({ messages });
              }
              // Sync message count + last-message preview from Memory (source of
              // truth) into local session metadata. The server does not persist
              // either on the session record, so this is what repopulates a row
              // after a page reload for the session being opened.
              if (messages.length > 0) {
                const lastWithText = [...messages].reverse().find((m) => m.content?.trim());
                const preview = lastWithText ? derivePreview(lastWithText.content) : undefined;
                set((state) => ({
                  sessions: state.sessions.map((s) =>
                    s.id === sessionId
                      ? {
                          ...s,
                          messageCount: messages.length,
                          ...(preview !== undefined ? { preview } : {}),
                        }
                      : s
                  ),
                }));
              }
            } catch {
              // Fallback: keep current messages (from cache)
            }
          },
        },
      }),
      {
        name: 'medialake-chat',
        partialize: (state) => ({
          isOpen: state.isOpen,
          activeSessionId: state.activeSessionId,
          // Only that an untouched local conversation was showing; it is not saved (its id would
          // be unknown to the server, and another tab shares this storage).
          // Kept while a reload's fresh draft is still waiting to start, so a second reload
          // before the panel mounts does not fall back to an older conversation.
          draftActive:
            state.reloadDraft ||
            (state.activeSessionId !== null &&
              state.localOnly[state.activeSessionId] !== undefined),
        }),
        merge: (persisted, current) => {
          const saved = (persisted ?? {}) as {
            isOpen?: boolean;
            activeSessionId?: string | null;
            draftActive?: boolean;
          };
          return {
            ...current,
            isOpen: saved.isOpen ?? current.isOpen,
            // A draft is not in this page any more: start a new one when the panel opens.
            activeSessionId: saved.draftActive ? null : (saved.activeSessionId ?? null),
            reloadDraft: !!saved.draftActive,
          };
        },
      }
    )
  )
);

/**
 * Everything the chat store holds about the old user or the old tenant goes when either changes:
 * the session list, the open chat, the unread dots, the staged prompt. This is the one place: sign-out,
 * a forced sign-out after a failed refresh, another user signing in and a tenant switch all change
 * the auth session, and none of them reloads the page. The first sign-in after a page load (no
 * user before) and a token refresh (same user, same tenant) keep what is there, so the open chat
 * survives a reload.
 */
function resetForIdentityChange() {
  identityEpoch += 1;
  sessionMessageCache.clear();
  useChatStore.setState({
    sessions: [],
    sessionsLoaded: false,
    unreadSessionIds: [],
    activeSessionId: null,
    messages: [],
    toolSteps: [],
    pendingActions: [],
    pendingPrompt: null,
    launchSpaceId: null,
    launchEmptyId: null,
    localOnly: {},
    sendAttempted: [],
    reloadDraft: false,
    error: null,
  });
}
// Back and forward are never a tile press: a launch mark still waiting goes with them.
if (typeof window !== 'undefined') {
  window.addEventListener('popstate', () => useChatStore.setState({ launchSpaceId: null }));
}

let lastIdentity = getAuthSession().user;
subscribeToAuthSession((session) => {
  const prev = lastIdentity;
  const next = session.user;
  lastIdentity = next;
  if (!prev) return;
  const userChanged = !next || next.id !== prev.id;
  const tenantChanged = !!next && !!prev.tenantId && next.tenantId !== prev.tenantId;
  if (userChanged || tenantChanged) resetForIdentityChange();
});

// PUBLIC API - Atomic Selectors (AGENTS.md rule F8)

/** A snapshot of the store, for effects that act after an await. */
export const getChatState = () => useChatStore.getState();
export const useChatIsOpen = () => useChatStore((state) => state.isOpen);
export const useChatViewVisible = () => useChatStore((state) => state.chatViewVisible);
/**
 * Whether this conversation exists in the page only (a launch's new conversation before its
 * first send). Reads of the server about it, such as its model choices, wait until it is made.
 */
export const useIsLocalOnly = (sessionId: string | null) =>
  useChatStore((state) => (sessionId ? state.localOnly[sessionId] !== undefined : false));

/**
 * The conversations to list: all but a launch's new conversation that has not been sent in yet
 * (the server has no row for it, and it is no use as a "recent" row). It is still the active
 * conversation, found by `useActiveSession`.
 */
export const useChatSessions = () => {
  const sessions = useChatStore((state) => state.sessions);
  const local = useChatStore((state) => state.localOnly);
  const attempted = useChatStore((state) => state.sendAttempted);
  return useMemo(
    () => sessions.filter((s) => local[s.id] === undefined || attempted.includes(s.id)),
    [sessions, local, attempted]
  );
};
export const useActiveSessionId = () => useChatStore((state) => state.activeSessionId);
export const useChatMessages = () => useChatStore((state) => state.messages);
export const useChatIsLoading = () => useChatStore((state) => state.isLoading);
export const useChatInputValue = () => useChatStore((state) => state.inputValue);
export const useChatError = () => useChatStore((state) => state.error);
export const useChatToolSteps = () => useChatStore((state) => state.toolSteps);
export const useChatPendingActions = () => useChatStore((state) => state.pendingActions);
export const useSessionsLoaded = () => useChatStore((state) => state.sessionsLoaded);

export const useUnreadSessionIds = () => useChatStore((state) => state.unreadSessionIds);
export const useUnreadCount = () => useChatStore((state) => state.unreadSessionIds.length);
export const usePendingPrompt = () => useChatStore((state) => state.pendingPrompt);

// Derived selectors
export const useActiveSession = () =>
  useChatStore((state) => state.sessions.find((s) => s.id === state.activeSessionId));

// Actions selector
export const useChatActions = () => useChatStore((state) => state.actions);

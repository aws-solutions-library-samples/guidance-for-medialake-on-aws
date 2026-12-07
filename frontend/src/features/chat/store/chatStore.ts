/**
 * Chat Store — server-backed session persistence.
 *
 * The store manages local UI state. Server sync happens through the sessions
 * API client (loadSessions/loadSessionMessages). localStorage persistence is
 * limited to the panel open state and active session pointer.
 */

import { create } from 'zustand';
import { persist, subscribeWithSelector } from 'zustand/middleware';
import { logger } from '@/utils/logger';
import { i18n } from '@/i18n';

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

// Per-session message cache — survives session switching within the same page lifecycle
const sessionMessageCache = new Map<string, ChatMessage[]>();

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

        actions: {
          openChat: () => set({ isOpen: true }),
          closeChat: () => set({ isOpen: false, chatViewVisible: false }),
          toggleChat: () => set((state) => ({ isOpen: !state.isOpen })),
          setChatViewVisible: (visible: boolean) => set({ chatViewVisible: visible }),

          createSession: (title) => {
            const sessionId = generateId();
            const defaultTitle = i18n.t('chat:SESSIONS.DEFAULT_TITLE');
            const newSession: ChatSession = {
              id: sessionId,
              title: title || defaultTitle,
              createdAt: Date.now(),
              updatedAt: Date.now(),
              messageCount: 0,
              // No explicit title was supplied, so the placeholder may later be
              // replaced by one derived from the first user message.
              titleIsPlaceholder: !title,
            };
            set((state) => ({
              sessions: [newSession, ...state.sessions],
              activeSessionId: sessionId,
              messages: [],
              toolSteps: [],
              pendingActions: [],
            }));

            // Start creating the session on the server up front, so it is usually
            // there before the user has finished typing. The first run awaits the
            // same memoised promise (`ensureServerSession`), so this only starts it.
            const created = import('../api/sessionsClient').then(({ ensureServerSession }) =>
              ensureServerSession(sessionId, title || defaultTitle)
            );
            serverCreates.set(sessionId, created);
            created.catch((err) => {
              logger.warn('[Chat] Server session create failed:', err);
            });

            return sessionId;
          },

          startConversation: async (text, options = {}) => {
            const prompt = text.trim();
            if (!prompt) return false;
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
              set((state) => ({
                pendingPrompt:
                  state.pendingPrompt?.sessionId === sessionId ? null : state.pendingPrompt,
              }));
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
              // Viewing a session clears its completed-turn indicator.
              unreadSessionIds: get().unreadSessionIds.filter((id) => id !== sessionId),
            });

            // Also fetch from server (updates cache)
            get().actions.loadSessionMessages(sessionId);
          },

          deleteSession: (sessionId) => {
            // Capture the session for restore-on-failure before removing it
            const removedSession = get().sessions.find((s) => s.id === sessionId);
            set((state) => {
              const newSessions = state.sessions.filter((s) => s.id !== sessionId);
              const newActiveId =
                state.activeSessionId === sessionId
                  ? newSessions[0]?.id || null
                  : state.activeSessionId;
              return {
                sessions: newSessions,
                activeSessionId: newActiveId,
                messages: state.activeSessionId === sessionId ? [] : state.messages,
                toolSteps: [],
                pendingActions: [],
              };
            });
            sessionMessageCache.delete(sessionId);
            // Delete on server — restore the session locally if it fails
            import('../api/sessionsClient').then(({ deleteServerSession }) => {
              deleteServerSession(sessionId).catch(() => {
                if (removedSession) {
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
            // Rename on server — revert the title locally if it fails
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
                if (previousTitle !== undefined) {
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
            try {
              const { listServerSessions } = await import('../api/sessionsClient');
              const fetched = await listServerSessions();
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
              set({ sessionsLoaded: true });
            }
          },

          loadSessionMessages: async (sessionId) => {
            try {
              const { listServerMessages } = await import('../api/sessionsClient');
              const { messages } = await listServerMessages(sessionId);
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
        }),
      }
    )
  )
);

// PUBLIC API - Atomic Selectors (AGENTS.md rule F8)

/** A snapshot of the store, for effects that act after an await. */
export const getChatState = () => useChatStore.getState();
export const useChatIsOpen = () => useChatStore((state) => state.isOpen);
export const useChatViewVisible = () => useChatStore((state) => state.chatViewVisible);
export const useChatSessions = () => useChatStore((state) => state.sessions);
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

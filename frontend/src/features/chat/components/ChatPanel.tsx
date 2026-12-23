/**
 * ChatPanel — redesigned with 3-view architecture.
 *
 * Views: sessions list → chat conversation → media gallery
 * Features: date-grouped sessions, message bubbles with avatars/timestamps,
 * inline media with save actions, drag-drop upload, tool progress, response actions.
 * Uses RAC components, semantic tokens, and glassmorphism surface classes.
 */

import { lazy, Suspense, useRef, useEffect, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import {
  Plus,
  MessageSquare,
  Search,
  ChevronRight,
  ArrowLeft,
  Image as ImageIcon,
  ChevronDown,
  ChevronUp,
  Pencil,
  Trash2,
  Maximize2,
} from 'lucide-react';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { Button } from '@/config/design-system';
import { Dialog, Spinner } from '@/shared/components/ui/primitives';
import {
  useChatIsOpen,
  useChatSessions,
  useChatMessages,
  useActiveSession,
  useChatActions,
  useUnreadSessionIds,
} from '../store';
import { getActiveSpaceId } from '@/shared/api/activeSpace';
import { getChatState, useIsLocalOnly } from '../store/chatStore';
import { chooseOpeningSession } from '../utils/openingSession';
import { dateLabelOrNull, usableTime } from '../utils/chatTime';
import { useApplyUiAction } from '../hooks/useApplyUiAction';
import type { ChatSession } from '../types';
// The thread view (assistant-ui thread primitives, markdown rendering, tool
// cards, generated-media rows) renders only while the panel is open on a
// conversation. Loading it through `import()` keeps it out of the shell chunk
// that every page downloads; the AG-UI RUNTIME stays eager in ChatRuntimeMount,
// so an in-flight run is unaffected by when this view's code arrives.
const AssistantChatView = lazy(() =>
  import('../runtime/AssistantChatView').then((m) => ({ default: m.AssistantChatView }))
);
import { useChatRuntimeStatus } from '../runtime/ChatAgentContext';
import { ChatRuntimeBoundary } from '../runtime/ChatRuntimeProvider';
import { useI18n } from '@/i18n';
import i18n from '@/i18n/i18n';

type ChatView = 'sessions' | 'chat' | 'media';

// Helpers

/** Resolve the active UI locale (e.g. "en", "fr") from i18n; fall back to "en". */
function activeLocale(): string {
  return i18n?.language || 'en';
}

/**
 * Locale-aware relative date via Intl.RelativeTimeFormat, seeded with the
 * active i18n language so FR renders "il y a 5 min" not "5m ago". Falls back to
 * a localized absolute date beyond a week.
 */
function formatRelativeDate(timestamp: number): string {
  const locale = activeLocale();
  const now = Date.now();
  const diff = now - timestamp;
  const minutes = Math.floor(diff / 60000);
  const hours = Math.floor(diff / 3600000);
  const days = Math.floor(diff / 86400000);
  const rtf = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  if (minutes < 1) return rtf.format(0, 'second');
  if (minutes < 60) return rtf.format(-minutes, 'minute');
  if (hours < 24) return rtf.format(-hours, 'hour');
  if (days < 7) return rtf.format(-days, 'day');
  return new Date(timestamp).toLocaleDateString(locale);
}

/** The relative date of a chat time, or null for a time that is not usable (the launcher's rule). */
const relativeDateOrNull = (timestamp: unknown): string | null =>
  dateLabelOrNull(timestamp, formatRelativeDate);

/** A chat row's date; none for a chat whose times are not usable. */
function SessionRowDate({ session }: { session: ChatSession }) {
  const label = relativeDateOrNull(usableTime(session.updatedAt) ?? session.createdAt);
  return label === null ? null : <span>{label}</span>;
}

/**
 * Lightweight markdown-to-HTML renderer for chat messages.
 * Handles: headers, bold, italic, lists, inline code, code blocks, line breaks.
 */

function groupSessionsByDate(sessions: ChatSession[]): [string, ChatSession[]][] {
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);
  const weekAgo = new Date(today);
  weekAgo.setDate(weekAgo.getDate() - 7);

  const groups: Record<string, ChatSession[]> = {
    Today: [],
    Yesterday: [],
    'This Week': [],
    Older: [],
  };

  sessions.forEach((session) => {
    const date = new Date(session.createdAt);
    if (date.toDateString() === today.toDateString()) groups.Today.push(session);
    else if (date.toDateString() === yesterday.toDateString()) groups.Yesterday.push(session);
    else if (date >= weekAgo) groups['This Week'].push(session);
    else groups.Older.push(session);
  });

  return Object.entries(groups).filter(([, s]) => s.length > 0);
}

/** Map the stable internal date-group key to its i18n key. */
const DATE_GROUP_I18N: Record<string, string> = {
  Today: 'chat:DATE_GROUPS.TODAY',
  Yesterday: 'chat:DATE_GROUPS.YESTERDAY',
  'This Week': 'chat:DATE_GROUPS.THIS_WEEK',
  Older: 'chat:DATE_GROUPS.OLDER',
};

// Sub-components

/** Single message bubble with avatar, name, timestamp, and optional media. */

// Main ChatPanel

export function ChatPanel() {
  const { t } = useI18n(['chat', 'common']);
  const isOpen = useChatIsOpen();
  const { ready: runtimeReady } = useChatRuntimeStatus();
  const sessions = useChatSessions();
  const messages = useChatMessages();
  const activeSession = useActiveSession();
  const activeIsLocal = useIsLocalOnly(activeSession?.id ?? null);
  const actions = useChatActions();
  const unreadSessionIds = useUnreadSessionIds();
  const { closeChat, createSession, selectSession, renameSession, deleteSession } = actions;
  const navigate = useNavigate();

  // Workflows launched from this chat (pipelineId → display name), so the
  // workflow-notification listener below can post a completion message when the
  // async run finishes (agent-launch golden path: "notify me when it's done").
  const launchedWorkflowsRef = useRef<Map<string, string>>(new Map());

  // Highlighted choice for a pending select_workflow card (↑/↓/Enter). Resets
  // to the first choice whenever a new selectable action arrives.
  // Execute a response action and update its outcome

  const handleApplyUiAction = useApplyUiAction();

  // When a workflow this chat launched finishes, post a completion message so
  // the agent "comes back and says it's done" (the async half of the golden
  // path). The bell/toast fire independently via useWebSocketNotifications;
  // this only adds the in-chat acknowledgement for a run WE started.
  useEffect(() => {
    const onWorkflowNotification = (e: Event) => {
      const n = (e as CustomEvent).detail as {
        type?: string;
        metadata?: Record<string, unknown>;
      };
      const pipelineId = (n?.metadata?.pipeline_id as string) || '';
      const name = launchedWorkflowsRef.current.get(pipelineId);
      if (!name) return; // not a workflow launched from this chat
      launchedWorkflowsRef.current.delete(pipelineId);
      actions.addMessage({
        role: 'assistant',
        content:
          n.type === 'job_failed'
            ? t('WORKFLOW_LAUNCH.FAILED', { name })
            : t('WORKFLOW_LAUNCH.FINISHED', { name }),
      });
    };
    window.addEventListener('workflow-notification', onWorkflowNotification);
    return () => window.removeEventListener('workflow-notification', onWorkflowNotification);
  }, [actions, t]);

  // The panel opens on a conversation, not on the session list.
  const [view, setView] = useState<ChatView>('chat');
  const [searchQuery, setSearchQuery] = useState('');
  const [collapsedSections, setCollapsedSections] = useState<Set<string>>(new Set());

  // Session rename/delete UI state
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [deleteTarget, setDeleteTarget] = useState<ChatSession | null>(null);
  const renameInputRef = useRef<HTMLInputElement>(null);

  // Load sessions from the server every time the panel opens, so message counts
  // and titles reflect turns completed since it was last opened (the count is
  // maintained server-side on interactive completion). A once-only load left the
  // sidebar showing stale 0 counts.
  useEffect(() => {
    if (!isOpen) return;
    // Opened in a Space a launcher tile just opened: start on a new conversation now, before
    // the list read, so nothing typed while the list loads can reach an older conversation.
    // The list read below keeps it (`loadSessions` holds on to a launch's conversation).
    const opening = getChatState();
    // Also the page loaded on an untouched local conversation: that one is gone, and an older
    // conversation must not stand in for it, so a new local one starts the same way.
    const launched =
      opening.reloadDraft ||
      (!!opening.launchSpaceId && opening.launchSpaceId === getActiveSpaceId());
    // The panel's view starts as `chat` when it mounts, so the new conversation is on screen.
    if (launched) actions.openLaunchConversation();
    void (async () => {
      await actions.loadSessions();
      // The launch already chose; the list read changes nothing about it.
      if (launched) {
        setView('chat');
        return;
      }
      const state = getChatState();
      // Opened by the prompt dock: its new conversation is the one to show, whatever the
      // list says, so the prompt is sent where the user expects it.
      if (state.pendingPrompt && state.pendingPrompt.sessionId === state.activeSessionId) {
        setView('chat');
        return;
      }
      const choice = chooseOpeningSession(state.activeSessionId, state.sessions);
      if (choice.kind === 'select') {
        if (choice.sessionId !== state.activeSessionId) selectSession(choice.sessionId);
      } else {
        createSession();
      }
      setView('chat');
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  // Also refetch when returning to the sessions list. A turn can complete
  // server-side while the user is looking at a different session; the list view
  // is where the unread dot + refreshed count need to appear, so reconcile at
  // that moment via loadSessions' server-state diff.
  useEffect(() => {
    if (isOpen && view === 'sessions') {
      void actions.loadSessions();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, isOpen]);

  // Mirror the on-screen conversation state into the store so ChatRunNotifier
  // can distinguish "watching this thread" (chat view visible) from "thread
  // active but the user is on the sessions/media view" — the latter should
  // still notify + flag unread when a run completes.
  useEffect(() => {
    actions.setChatViewVisible(isOpen && view === 'chat');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, view]);

  // Switch to chat view when the active session *id* changes to a real session
  // (e.g. an activeSessionId restored from persistence on open, or a row click).
  // Keyed on the id — not the session object — so background re-sorts and
  // unread bumps (which mint new session object references) don't re-fire this
  // and bounce the user back to chat while they're on the sessions list.
  const lastActiveIdRef = useRef<string | null>(null);
  useEffect(() => {
    const id = activeSession?.id ?? null;
    if (id && id !== lastActiveIdRef.current && view === 'sessions') {
      setView('chat');
    }
    lastActiveIdRef.current = id;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession?.id]);

  // Scroll and input focus are owned by the AG-UI thread (AssistantThread).

  // Retry: re-send the last user message after an error.

  /**
   * Panel-level keyboard affordances layered on top of the composer's own
   * mention navigation. The composer runs this first and yields whenever it
   * sees `defaultPrevented`, so these only fire with an empty input — typing
   * (including `@` mention flows) always wins.
   */

  const handleNewSession = () => {
    // No title argument: the store applies the placeholder and marks it as such,
    // so the first user message can supply a real title.
    createSession();
    setView('chat');
  };

  const handleSessionClick = (session: ChatSession) => {
    selectSession(session.id);
    setView('chat');
  };

  const handleBackToSessions = () => {
    setView('sessions');
  };

  const startRename = (session: ChatSession) => {
    setRenamingSessionId(session.id);
    setRenameValue(session.title);
  };

  // Focus the rename field once it has mounted for the session being renamed.
  useEffect(() => {
    if (renamingSessionId) renameInputRef.current?.focus();
  }, [renamingSessionId]);

  const commitRename = () => {
    const title = renameValue.trim();
    if (renamingSessionId && title) {
      renameSession(renamingSessionId, title);
    }
    setRenamingSessionId(null);
    setRenameValue('');
  };

  const cancelRename = () => {
    setRenamingSessionId(null);
    setRenameValue('');
  };

  const handleRenameKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      commitRename();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      cancelRename();
    }
  };

  const confirmDelete = () => {
    if (deleteTarget) {
      const wasActive = activeSession?.id === deleteTarget.id;
      deleteSession(deleteTarget.id);
      if (wasActive) {
        setView('sessions');
      }
    }
    setDeleteTarget(null);
  };

  const toggleSection = (section: string) => {
    setCollapsedSections((prev) => {
      const next = new Set(prev);
      if (next.has(section)) {
        next.delete(section);
      } else {
        next.add(section);
      }
      return next;
    });
  };

  // Filter sessions by search
  const filteredSessions = sessions.filter((s) =>
    s.title.toLowerCase().includes(searchQuery.toLowerCase())
  );
  const groupedSessions = groupSessionsByDate(filteredSessions);

  // SESSIONS LIST VIEW
  const renderSessionsView = () => (
    <div className="flex flex-col h-full">
      {/* Header */}
      <div className="px-4 py-3 border-b border-[var(--color-border)]">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-base font-semibold text-[var(--color-text)]">
            {t('chat:SESSIONS.HEADER')}
          </h2>
          <Button variant="primary" onPress={handleNewSession} className="text-sm">
            <Plus className="w-4 h-4 mr-1" />
            {t('chat:SESSIONS.NEW')}
          </Button>
        </div>
        <div className="relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--color-text-tertiary)]" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder={t('chat:SESSIONS.SEARCH_PLACEHOLDER')}
            className="w-full pl-9 pr-3 py-2 rounded-lg bg-[var(--color-surface)] border border-[var(--color-border)] text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-tertiary)] focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)]/30"
          />
        </div>
      </div>

      {/* Sessions list */}
      <div className="flex-1 overflow-y-auto">
        {filteredSessions.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full p-8 text-center">
            <MessageSquare className="w-12 h-12 mb-3 text-[var(--color-text-tertiary)]" />
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t('chat:SESSIONS.NONE_FOUND')}
            </p>
            <Button variant="primary" onPress={handleNewSession} className="mt-4 text-sm">
              {t('chat:MESSAGES.EMPTY')}
            </Button>
          </div>
        ) : (
          <div className="py-1">
            {groupedSessions.map(([dateGroup, groupSessions]) => {
              const isCollapsed = collapsedSections.has(dateGroup);
              return (
                <div key={dateGroup}>
                  {/* Date group header */}
                  <button
                    onClick={() => toggleSection(dateGroup)}
                    className="sticky top-0 z-10 w-full flex items-center justify-between px-4 py-2 text-xs font-semibold text-[var(--color-text-secondary)] bg-[var(--color-surface)]/80 overlay-blur hover:bg-[var(--color-surface-variant)]/50 transition-colors"
                  >
                    <span>{t(DATE_GROUP_I18N[dateGroup] ?? dateGroup)}</span>
                    <div className="flex items-center gap-2">
                      <span className="text-[10px] text-[var(--color-text-tertiary)]">
                        {groupSessions.length}
                      </span>
                      {isCollapsed ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronUp className="w-3.5 h-3.5" />
                      )}
                    </div>
                  </button>

                  {/* Session cards */}
                  {!isCollapsed && (
                    <div className="space-y-0.5 px-2">
                      {groupSessions.map((session) => (
                        <div
                          key={session.id}
                          role="button"
                          tabIndex={0}
                          onClick={() => {
                            if (renamingSessionId !== session.id) handleSessionClick(session);
                          }}
                          onKeyDown={(e) => {
                            if (
                              (e.key === 'Enter' || e.key === ' ') &&
                              renamingSessionId !== session.id &&
                              e.target === e.currentTarget
                            ) {
                              e.preventDefault();
                              handleSessionClick(session);
                            }
                          }}
                          className="w-full p-3 rounded-lg text-left group hover:bg-[var(--color-surface-variant)]/50 transition-colors cursor-pointer"
                        >
                          <div className="flex items-start justify-between mb-1">
                            {renamingSessionId === session.id ? (
                              <input
                                ref={renameInputRef}
                                type="text"
                                value={renameValue}
                                onChange={(e) => setRenameValue(e.target.value)}
                                onKeyDown={handleRenameKeyDown}
                                onBlur={commitRename}
                                onClick={(e) => e.stopPropagation()}
                                aria-label={t('chat:SESSIONS.RENAME')}
                                className="flex-1 text-sm font-medium text-[var(--color-text)] bg-[var(--color-surface)] border border-[var(--color-primary)] rounded px-2 py-0.5 focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)]/30"
                              />
                            ) : (
                              <h3 className="text-sm font-medium text-[var(--color-text)] group-hover:text-[var(--color-primary)] line-clamp-1 flex-1 transition-colors">
                                {unreadSessionIds.includes(session.id) && (
                                  <span
                                    aria-hidden="true"
                                    className="inline-block w-2 h-2 mr-1.5 -mt-0.5 align-middle rounded-full bg-gradient-to-r from-secondary to-primary animate-pulse-badge"
                                  />
                                )}
                                {session.title}
                              </h3>
                            )}
                            <div className="flex items-center gap-0.5 flex-shrink-0 ml-2">
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  startRename(session);
                                }}
                                aria-label={t('chat:SESSIONS.RENAME')}
                                className="p-1 rounded opacity-0 group-hover:opacity-100 hover:bg-[var(--color-surface-variant)] text-[var(--color-text-tertiary)] hover:text-[var(--color-primary)] transition-all"
                              >
                                <Pencil className="w-3.5 h-3.5" />
                              </button>
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setDeleteTarget(session);
                                }}
                                aria-label={t('chat:SESSIONS.DELETE')}
                                className="p-1 rounded opacity-0 group-hover:opacity-100 hover:bg-[var(--color-danger)]/10 text-[var(--color-text-tertiary)] hover:text-[var(--color-danger)] transition-all"
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                              <ChevronRight className="w-4 h-4 text-[var(--color-text-tertiary)]" />
                            </div>
                          </div>
                          <p className="text-xs text-[var(--color-text-secondary)] line-clamp-1 mb-1.5">
                            {/* Only claim emptiness when the session really is empty.
                                A preview is only cached for turns this client
                                observed, so a session with messages can legitimately
                                have none — previously that rendered "No messages yet"
                                directly above a message count of 8. */}
                            {session.preview ||
                              (session.messageCount > 0
                                ? t('chat:SESSIONS.PREVIEW_UNAVAILABLE', {
                                    defaultValue: 'Open to view messages',
                                  })
                                : t('chat:SESSIONS.NO_MESSAGES'))}
                          </p>
                          <div className="flex items-center gap-3 text-[10px] text-[var(--color-text-tertiary)]">
                            <span className="flex items-center gap-1">
                              <MessageSquare className="w-3 h-3" />
                              {session.messageCount}
                            </span>
                            <SessionRowDate session={session} />
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );

  // MEDIA GALLERY VIEW
  const renderMediaView = () => {
    // Extract images from messages
    const mediaItems: { url: string; alt: string }[] = [];
    messages.forEach((msg) => {
      const regex = /!\[([^\]]*)\]\(([^)]+)\)/g;
      let m;
      while ((m = regex.exec(msg.content)) !== null) {
        mediaItems.push({ alt: m[1], url: m[2] });
      }
    });

    return (
      <div className="flex flex-col h-full">
        <div className="px-4 py-3 border-b border-[var(--color-border)] flex items-center gap-3">
          <button
            onClick={() => setView('chat')}
            className="p-1.5 rounded-lg hover:bg-[var(--color-surface-variant)] transition-colors"
          >
            <ArrowLeft className="w-5 h-5 text-[var(--color-text-secondary)]" />
          </button>
          <div>
            <h2 className="text-base font-semibold text-[var(--color-text)]">
              {t('chat:MEDIA.TITLE')}
            </h2>
            <p className="text-xs text-[var(--color-text-tertiary)]">
              {t('chat:MEDIA.ITEMS_COUNT', { count: mediaItems.length })}
            </p>
          </div>
        </div>
        <div className="flex-1 overflow-y-auto p-4">
          {mediaItems.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-full text-center">
              <ImageIcon className="w-10 h-10 mb-2 text-[var(--color-text-tertiary)]" />
              <p className="text-sm text-[var(--color-text-secondary)]">{t('chat:MEDIA.EMPTY')}</p>
            </div>
          ) : (
            <div className="grid grid-cols-2 gap-3">
              {mediaItems.map((item, idx) => (
                <div
                  key={idx}
                  className="rounded-lg overflow-hidden border border-[var(--color-border)]"
                >
                  <img
                    src={item.url}
                    alt={item.alt}
                    className="w-full aspect-square object-cover"
                  />
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    );
  };

  // CHAT VIEW
  const mediaCount = messages.reduce((count, msg) => {
    const matches = msg.content.match(/!\[/g);
    return count + (matches?.length || 0);
  }, 0);

  // Chat header only. The runtime-bearing AssistantChatView is mounted once at
  // the panel body (below) so it persists across view switches — a run started
  // here keeps streaming after the user returns to the sessions list, letting
  // thread.runEnd drive the completion toast + unread flag.
  const renderChatHeader = () => (
    <div className="flex flex-col">
      {/* Chat header */}
      <div className="px-4 py-3 border-b border-[var(--color-border)]">
        <div className="flex items-center gap-3">
          <button
            onClick={handleBackToSessions}
            className="p-1.5 rounded-lg hover:bg-[var(--color-surface-variant)] transition-colors"
          >
            <ArrowLeft className="w-5 h-5 text-[var(--color-text-secondary)]" />
          </button>
          <div className="flex-1 min-w-0 group/header">
            <div className="flex items-center gap-1.5">
              {activeSession && renamingSessionId === activeSession.id ? (
                <input
                  ref={renameInputRef}
                  type="text"
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={handleRenameKeyDown}
                  onBlur={commitRename}
                  aria-label={t('chat:SESSIONS.RENAME')}
                  className="flex-1 min-w-0 text-base font-semibold text-[var(--color-text)] bg-[var(--color-surface)] border border-[var(--color-primary)] rounded px-2 py-0.5 focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)]/30"
                />
              ) : (
                <>
                  <h2 className="text-base font-semibold text-[var(--color-text)] truncate">
                    {activeSession?.title || t('chat:SESSIONS.NEW')}
                  </h2>
                  {activeSession && (
                    <>
                      <button
                        onClick={() => startRename(activeSession)}
                        aria-label={t('chat:SESSIONS.RENAME')}
                        className="p-1 rounded flex-shrink-0 opacity-0 group-hover/header:opacity-100 hover:bg-[var(--color-surface-variant)] text-[var(--color-text-tertiary)] hover:text-[var(--color-primary)] transition-all"
                      >
                        <Pencil className="w-3.5 h-3.5" />
                      </button>
                      <button
                        onClick={() => setDeleteTarget(activeSession)}
                        aria-label={t('chat:SESSIONS.DELETE')}
                        className="p-1 rounded flex-shrink-0 opacity-0 group-hover/header:opacity-100 hover:bg-[var(--color-danger)]/10 text-[var(--color-text-tertiary)] hover:text-[var(--color-danger)] transition-all"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </>
                  )}
                </>
              )}
            </div>
            <p className="text-xs text-[var(--color-text-tertiary)]">
              {t('chat:SESSION.MESSAGES_COUNT', { count: messages.length })}
              {relativeDateOrNull(activeSession?.createdAt) !== null &&
                ` ${t('chat:SESSION.CREATED', { date: relativeDateOrNull(activeSession?.createdAt) })}`}
            </p>
          </div>
          {/* Not for a conversation the server does not have yet: its address would not open
              after a reload. It shows from the first send on. */}
          {activeSession && !activeIsLocal && (
            <button
              onClick={() => {
                closeChat();
                void navigate({ to: '/chat/$sessionId', params: { sessionId: activeSession.id } });
              }}
              aria-label={t('chat:PANEL.EXPAND', { defaultValue: 'Expand chat' })}
              className="p-1.5 rounded-lg hover:bg-[var(--color-surface-variant)] transition-colors"
            >
              <Maximize2 className="w-4 h-4 text-[var(--color-text-secondary)]" />
            </button>
          )}
          {mediaCount > 0 && (
            <button
              onClick={() => setView('media')}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[var(--color-primary)]/10 text-[var(--color-primary)] hover:bg-[var(--color-primary)]/20 transition-colors"
            >
              <ImageIcon className="w-4 h-4" />
              <span className="text-sm font-semibold">
                {t('chat:MEDIA.COUNT', { count: mediaCount })}
              </span>
            </button>
          )}
        </div>
      </div>
    </div>
  );

  // Persistent runtime + thread. Mounted once whenever the panel is open, shown
  // only in the chat view. Keeping it mounted across the sessions/media views
  // (rather than unmounting with the view) is what lets a run keep streaming and
  // emit thread.runEnd after the user leaves the conversation.
  // The visible thread. The AG-UI runtime itself lives at the app shell
  // (ChatRuntimeMount), so this is purely a view: closing the panel or leaving
  // the conversation no longer cancels an in-flight run.
  const renderThread = () => (
    <div className="flex flex-col flex-1 min-h-0">
      <Suspense
        fallback={
          <div className="flex flex-1 items-center justify-center" aria-busy="true">
            <Spinner size="md" />
          </div>
        }
      >
        {runtimeReady ? (
          // The assistant-ui provider lives here, not at the app shell: its
          // appearance remounts only the thread view.
          <ChatRuntimeBoundary
            fallback={
              <div className="flex flex-1 items-center justify-center" aria-busy="true">
                <Spinner size="md" />
              </div>
            }
          >
            <AssistantChatView onApplyAction={handleApplyUiAction} density="compact" />
          </ChatRuntimeBoundary>
        ) : (
          // Not configured / still loading: the view renders its own status.
          <AssistantChatView onApplyAction={handleApplyUiAction} density="compact" />
        )}
      </Suspense>
    </div>
  );

  // RENDER
  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={closeChat}
      title={t('chat:TITLE')}
      initialWidth={420}
      minWidth={360}
      maxWidth={600}
      zIndex={45}
      ariaLabel={t('chat:TITLE')}
    >
      <div className="flex flex-col h-full min-h-0" data-onboarding="chat-panel">
        {view === 'sessions' && renderSessionsView()}
        {view === 'chat' && renderChatHeader()}
        {view === 'media' && renderMediaView()}
        {view === 'chat' && renderThread()}
      </div>

      {/* Delete confirmation dialog */}
      <Dialog
        isOpen={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        size="sm"
        aria-label={t('chat:SESSIONS.DELETE')}
      >
        <div className="space-y-4">
          <div className="flex items-center gap-3">
            <div className="flex-shrink-0 w-10 h-10 rounded-full bg-[var(--color-danger)]/10 flex items-center justify-center">
              <Trash2 className="w-5 h-5 text-[var(--color-danger)]" />
            </div>
            <div className="min-w-0">
              <h3 className="text-base font-semibold text-[var(--color-text)]">
                {t('chat:SESSIONS.DELETE')}
              </h3>
              <p className="text-sm text-[var(--color-text-secondary)] truncate">
                {deleteTarget?.title}
              </p>
            </div>
          </div>
          <p className="text-sm text-[var(--color-text-secondary)]">
            {t('chat:SESSIONS.DELETE_CONFIRM')}
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onPress={() => setDeleteTarget(null)} className="text-sm">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button variant="danger" onPress={confirmDelete} className="text-sm">
              <Trash2 className="w-4 h-4 mr-1" />
              {t('common:ACTIONS.DELETE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </SlidePanel>
  );
}

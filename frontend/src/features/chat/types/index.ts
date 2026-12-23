/**
 * Chat Feature - Type Definitions (server-backed)
 */

/**
 * Represents a single chat message
 */
/**
 * One Bedrock Converse content block, as stored in a Strands `SessionMessage`.
 *
 * Only the shapes the transcript renders are described; anything else passes
 * through untouched, because the store is not ours to constrain and dropping an
 * unrecognised block is how history lost tool results in the first place.
 */
export interface ContentBlock {
  text?: string;
  toolUse?: { toolUseId: string; name: string; input?: unknown };
  toolResult?: {
    toolUseId: string;
    status?: string;
    content?: Array<{ text?: string; json?: unknown }>;
  };
  [key: string]: unknown;
}

export interface ChatMessage {
  /**
   * A user message whose text the server keeps by reference (a part over 64 KiB): the read
   * returns no text for it. Set only when true, by `listServerMessages`.
   */
  heldByReference?: boolean;
  id: string;
  role: 'user' | 'assistant' | 'system';
  /** Prose only — previews, titles, summaries. */
  content: string;
  /**
   * The message's Converse blocks, when it came from stored history.
   *
   * Carried separately from `content` so a caller that only wants prose is
   * unaffected, while the transcript can reconstruct tool calls, tool results and
   * the media references inside them.
   */
  blocks?: ContentBlock[];
  /**
   * Stored parts the transcript renders as they are (media.generated),
   * in their stored order.
   */
  renderParts?: Array<{
    id: string;
    type: string;
    version: string;
    payload: Record<string, unknown>;
  }>;
  timestamp: number;
  /** Optional metadata like tokens used, model, etc. */
  metadata?: {
    turnId?: string;
    responseActions?: ResponseActionProposal[];
    usage?: { inputTokens: number; outputTokens: number };
    isFinalized?: boolean;
    [key: string]: unknown;
  };
}

/**
 * Represents a chat session (server-backed)
 */
export interface ChatSession {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  /** Preview of the last message */
  preview?: string;
  /** Number of messages in the session */
  messageCount: number;
  /** The agent this session is bound to */
  agentId?: string;
  /**
   * True while the title is still the auto-generated placeholder, so it may be
   * replaced by a title derived from the first user message. Explicit flag
   * rather than comparing against the translated default, which would be
   * locale-dependent. Cleared once a title is derived or the user renames.
   */
  titleIsPlaceholder?: boolean;
}

/**
 * Response Action proposal from the agent
 */
export interface ResponseActionProposal {
  actionId: string;
  actionType: ResponseActionType;
  payload: Record<string, unknown>;
  summary: string;
  outcome?: ResponseActionOutcome;
}

/**
 * Response Action types.
 *
 * The agent proposes these; the user applies them in the browser via
 * ChatPanel.handleApplyAction (executed with the user's own JWT). The extended
 * set below (set_filter, select_rows, open_drawer, bulk_tag, run_workflow) is
 * the deterministic UI-mechanics vocabulary — see agents-interface-gateway
 * spec, Deploy D.
 */
export type ResponseActionType =
  | 'update_selection'
  | 'apply_search_filter'
  | 'navigate'
  | 'save_media_result'
  | 'apply_canvas_change_set'
  | 'trigger_pipeline'
  | 'create_workflow'
  // Extended deterministic UI-action vocabulary (Deploy D)
  | 'set_filter'
  | 'select_rows'
  | 'open_drawer'
  | 'bulk_tag'
  | 'run_workflow'
  // Agent-launch golden path: a keyboard-selectable list of workflows the user
  // picks one of (↑/↓ + Enter); selecting launches it on the asset.
  | 'select_workflow';

/**
 * Outcome of a response action proposal
 */
export type ResponseActionOutcome = 'pending' | 'applied' | 'dismissed' | 'failed';

/**
 * Tool step progress event
 */
export interface ToolStepEvent {
  toolUseId: string;
  toolId: string;
  label: string;
  phase: 'started' | 'in_progress' | 'completed' | 'failed';
  detail?: Record<string, unknown>;
}

/**
 * Chat panel state
 */
export interface ChatState {
  /** Whether the chat panel is open */
  isOpen: boolean;
  /**
   * Whether the conversation (chat) view is the one currently on screen — i.e.
   * the panel is open AND showing the active thread, not the sessions list or
   * media view. Lets the run notifier tell "watching this thread" from "the
   * thread is active but the user is elsewhere in the panel".
   */
  chatViewVisible: boolean;
  /** All chat sessions */
  sessions: ChatSession[];
  /** Currently active session ID */
  activeSessionId: string | null;
  /** Messages for the active session */
  messages: ChatMessage[];
  /** Whether a message is currently being sent/received */
  isLoading: boolean;
  /** Current input value */
  inputValue: string;
  /** Error message if any */
  error: string | null;
  /** In-flight tool steps for the current turn */
  toolSteps: ToolStepEvent[];
  /** Pending response action proposals awaiting user review */
  pendingActions: ResponseActionProposal[];
  /** Whether sessions are loaded from server */
  sessionsLoaded: boolean;
  /**
   * Session ids with a completed turn the user hasn't seen yet — a turn that
   * finished while its session wasn't the active, on-screen conversation.
   * Drives the AI-Assistant badge, the session-row dot, and the toast.
   */
  unreadSessionIds: string[];
  /**
   * A question from the prompt dock waiting to be sent in its new session, once the panel's
   * thread is ready. Never persisted: a reload must not resend it.
   */
  pendingPrompt: { sessionId: string; text: string } | null;
  /**
   * The Space a launcher tile press just opened: the panel there starts on a new conversation
   * the first time it opens. Never persisted, so a reload cannot fire it again. Cleared when that
   * Space is left, by any explicit choice of conversation, and on a tenant or user change.
   */
  launchSpaceId: string | null;
  /**
   * The empty conversation a launch made, until its first send. Never persisted. A later launch
   * reuses it, so presses with no message leave one empty conversation, not a pile.
   */
  launchEmptyId: string | null;
  /**
   * The conversations that exist in this page only, by id, with the title the server create will
   * carry. A launch's new conversation is one until its first send: nothing is asked of the
   * server for it (no create, no history, no rename, no delete), and it is left out of the lists
   * of other screens. Never persisted; emptied on a tenant or user change.
   */
  localOnly: Record<string, string>;
  /**
   * Local-only conversations a message was sent in. They are listed (the typed message lives in
   * them, so a failed first create must not hide it), though the server still has no row.
   */
  sendAttempted: string[];
  /**
   * The page was loaded while an untouched local conversation was the active one (only that fact
   * is kept in the browser, never the id). The panel then starts a fresh one, not an older
   * conversation. Cleared by any choice of conversation.
   */
  reloadDraft: boolean;
}

/**
 * Chat store actions
 */
export interface ChatActions {
  /** Open the chat panel */
  openChat: () => void;
  /** Close the chat panel */
  closeChat: () => void;
  /** Set whether the conversation view is currently on screen. */
  setChatViewVisible: (visible: boolean) => void;
  /** Toggle the chat panel */
  toggleChat: () => void;
  /** Create a new chat session */
  createSession: (title?: string) => string;
  /** Select a chat session */
  selectSession: (sessionId: string) => void;
  /** Make no session active and drop the transcript on screen (the session is kept). */
  clearActiveSession: () => void;
  /** A launcher tile for this Space was pressed: its panel starts on a new conversation. */
  markLaunch: (spaceId: string) => void;
  /** Drop the launch mark (the Space was left, or the user chose a conversation). */
  clearLaunch: () => void;
  /** A message was sent in this conversation: a later launch must not reuse it as empty. */
  noteSent: (sessionId: string) => void;
  /**
   * Show the conversation a launch starts on: the empty one a past launch made when it is still
   * empty, else a new one. Touches no other conversation, cache or waiting prompt.
   */
  openLaunchConversation: () => string;
  /**
   * Make sure the conversation is on the server before a run starts in it. A local-only one is
   * created now, with its title, and then stops being local-only; a failure leaves it local so
   * the next send tries again. Any other conversation: the usual create, which is a no-op once made.
   */
  ensureSessionOnServer: (sessionId: string) => Promise<void>;
  /** Delete a chat session */
  deleteSession: (sessionId: string) => void;
  /** Rename a chat session */
  renameSession: (sessionId: string, title: string) => void;
  /**
   * Update a session's derived list metadata (last-message preview, message
   * count). Local only — these are derived from the live message stream, which
   * the AG-UI runtime owns, so the store is not the source of truth for them.
   */
  updateSessionMeta: (sessionId: string, meta: { preview?: string; messageCount?: number }) => void;
  /** Add a message to the active session */
  addMessage: (message: Omit<ChatMessage, 'id' | 'timestamp'>) => void;
  /** Set messages for active session (for loading from API) */
  setMessages: (messages: ChatMessage[]) => void;
  /** Set loading state */
  setLoading: (loading: boolean) => void;
  /** Set input value */
  setInputValue: (value: string) => void;
  /** Set error */
  setError: (error: string | null) => void;
  /** Clear error */
  clearError: () => void;
  /** Append a streaming text delta to the active assistant message. */
  appendAssistantDelta: (text: string) => void;
  /** Add a tool step event */
  addToolStep: (step: ToolStepEvent) => void;
  /** Clear tool steps (on turn completion) */
  clearToolSteps: () => void;
  /** Add a response action proposal */
  addResponseAction: (action: ResponseActionProposal) => void;
  /** Update a response action outcome */
  updateActionOutcome: (actionId: string, outcome: ResponseActionOutcome) => void;
  /** Clear pending actions */
  clearPendingActions: () => void;
  /** Send a message (will call API) */
  sendMessage: (content: string) => Promise<void>;
  /**
   * Start a NEW conversation with `text` as its first message and open the panel on it.
   *
   * Creates the session, waits until the server has it (so the panel's session, options and
   * messages requests do not 404), parks the mentions and page-context choice for the first
   * run, and opens the panel. The panel's thread sends the prompt (`takePendingPrompt`).
   * Resolves `false`, leaving the panel closed, when the server session could not be created.
   */
  startConversation: (
    text: string,
    options?: Partial<import('../store/runContext').RunContext>
  ) => Promise<boolean>;
  /** Take the pending prompt for `sessionId`, once. `null` when there is none for it. */
  takePendingPrompt: (sessionId: string) => string | null;
  /** Load sessions from server */
  loadSessions: () => Promise<void>;
  /** Load messages for a session from server */
  loadSessionMessages: (sessionId: string) => Promise<void>;
  /** Set sessions (from server load) */
  setSessions: (sessions: ChatSession[]) => void;
  /** Mark sessions as loaded */
  setSessionsLoaded: (loaded: boolean) => void;
  /**
   * Flag a session as having an unseen completed turn (fired on thread.runEnd
   * when the session isn't the active on-screen conversation). Also bumps the
   * session's updatedAt so it surfaces to the top of the newest-first list.
   */
  markSessionUnread: (sessionId: string) => void;
  /** Clear a session's unread flag (on view / open). */ clearSessionUnread: (
    sessionId: string
  ) => void;
}

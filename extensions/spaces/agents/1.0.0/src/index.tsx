/**
 * Agents: three rounded panels that reach the bottom of the window: the session list on the
 * left, the conversation in the middle, the results tabs on the right (R 13).
 *
 * It draws its own `main` landmark (`fullHeight`). Wide windows (1280 px and
 * up) show all three; 768 to 1279 px show the sessions as a rail and the results as a sheet over
 * the chat; under 768 px the sessions are a drawer and the results a full-screen sheet.
 *
 * Built from the parts of the full-page chat (`ExpandedChatPage`): the same thread and
 * composer against the same per-session runtime, which the shell keeps mounted, so a run
 * started elsewhere keeps streaming here. The path below `/s/agents/` is the selected session.
 *
 * - Session status comes from the server (`useSessionStatuses`); the unread marker from the
 *   chat store, which keeps it in the browser (R 15, 16).
 * - The results tabs are rebuilt from the thread and the session's stored item
 *   (`useSessionTabs`). While Agents is open it offers the agent the `results_refine` page
 *   tool (R 17), and the agent's navigation actions open or focus a tab (R 22a).
 * - Selecting a tab brings its message into view; clicking a message focuses its tab (R 19).
 */
import {
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react';
import { useAuiState } from '@assistant-ui/react';
import { Dialog as RacDialog, Modal, ModalOverlay } from 'react-aria-components';
import { useI18n } from '@/i18n';
import { Button, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { threadToMarkdown } from './threadMarkdown';
import { useGlobalShortcut } from '@/hooks/useGlobalShortcuts';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { AssistantChatView } from '@/features/chat/runtime/AssistantChatView';
import { ChatRuntimeBoundary } from '@/features/chat/runtime/ChatRuntimeProvider';
import { useChatRuntimeStatus } from '@/features/chat/runtime/ChatAgentContext';
import { useFrontendToolRegistry } from '@/features/chat/runtime/frontendToolRegistry';
import { onRunStopped } from '@/features/chat/runtime/turnController';
import type { UiActionData } from '@/features/chat/runtime/AssistantActionRenderers';
import { useApplyUiAction } from '@/features/chat/hooks/useApplyUiAction';
import { useCanUseAssistant } from '@/features/chat/hooks/useCanUseAssistant';
import {
  useActiveSessionId,
  useChatActions,
  useChatSessions,
  useUnreadSessionIds,
} from '@/features/chat/store';
import { getChatState } from '@/features/chat/store/chatStore';
import { registerInFlightWork, tenantChangeState } from '@/shared/utils/inFlightWork';
import { UserContext } from '@/authorization';
import {
  getAuthSession,
  subscribeToAuthSession,
  useAuthUser,
} from '@/features/auth/store/authStore';
import { useSpace } from '@/features/spaces/context';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import { useDeleteSpacePreference } from '@/features/spaces/preferences';
import { logger } from '@/utils/logger';
import type { ResolvedReference } from '@/features/chat/mentions/types';
import { ConversationHeader } from './ConversationHeader';
import { StartScreen } from './StartScreen';
import {
  clampResultsWidth,
  clampSessionsWidth,
  layoutStorageKey,
  maxResultsWidth,
  RESULTS_WIDTH,
  SESSIONS_WIDTH,
  type ViewportMode,
} from './layoutPrefs';
import { ResizeHandle } from './ResizeHandle';
import { StepResultsContext, type StepResultsLinks } from '@/features/chat/thread/stepResults';
import { activityOf, resultsOpenFor, stepLinks } from './panelRules';
import { ResultsArea, type FixedTab } from './ResultsArea';
import { ResultsPanelFrame } from './ResultsPanel';
import { SessionList, type ListedSession } from './SessionList';
import { useStoredLayout } from './useStoredLayout';
import { usePins } from './usePins';
import { useFolders } from './useFolders';
import { FolderConfirmDialog, FolderNameDialog } from './FolderDialogs';
import { FolderDrag } from './FolderDrag';
import { FolderPicker } from './FolderPicker';
import {
  addFolder,
  moveConversation,
  newFolderId,
  renameFolder,
  type FolderError,
} from './sessionFolders';
import { useViewportMode } from './useViewportMode';
import { tabRequestOfAction } from './navActions';
import { ComposerRunningReporter } from './composerRunning';
import { rowStatus, useRefreshSessionStatuses, useSessionStatuses } from './sessionStatus';
import { useSessionTabs, tabsKey, type SessionTabs } from './useSessionTabs';
import { useThreadHistory } from './useThreadHistory';
import type { ResultsTab } from './tabRules';

export default function AgentsSpace() {
  const t = useSpaceT();
  const canUseAssistant = useCanUseAssistant();

  if (!canUseAssistant) {
    return (
      // A `main` of its own: the frame's area gives up its role for this Space.
      <main className="flex flex-1 items-center justify-center p-8">
        <p role="status" className="max-w-md text-sm text-text-secondary">
          {t('STATUS.UNAVAILABLE')}
        </p>
      </main>
    );
  }
  return <AgentsWorkspace />;
}

/** What the thread's steps need to link to a results tab (see `SessionResults`). */
interface StepsBridge {
  links: Map<string, string>;
  open: (tabId: string) => void;
}

/** This Space draws its own `main`, so the frame's area gives up that role. */
export const fullHeight = true;

/** The look every panel shares: rounded, a thin border, the theme's surface. */
const PANEL = 'rounded-xl border border-[var(--surface-border)] bg-[var(--surface-bg)]';
/** A drawer or sheet floats over the chat, so its surface is the solid one. */
const SHEET = 'rounded-xl border border-[var(--surface-border)] bg-[var(--surface-raised-bg)]';
/** Longest title a rename accepts. */
const RENAME_MAX = 200;

/** The folder box that is open, if any. */
type FolderDialog =
  | { kind: 'create'; chatId?: string; chatTitle?: string }
  | { kind: 'rename'; id: string; name: string }
  | { kind: 'delete'; id: string; name: string; count: number }
  | { kind: 'move'; sessionId: string; title: string }
  | { kind: 'startover' };

/** A name problem shows under the box; a cap goes to the hook, which says so with a message. */
const NAME_PROBLEMS: ReadonlySet<FolderError> = new Set([
  'name-empty',
  'name-long',
  'name-duplicate',
]);

/**
 * Kept across mounts, because a tenant switch remounts the frame while a start can still run.
 * - `startedIn`: the tenant each conversation the start box made was made under. One made under
 *   another tenant is never listed or opened here (N2). shortcut: grows by one id per start,
 *   for the page's life; clear it on sign-out if that ever matters.
 * - `unsentByTenant`: a first message that was not sent, by user and tenant, shown again as not
 *   sent when that user's start box in that tenant mounts (N1).
 * Both are emptied when the signed-in user changes or signs out: sign-out does not reload the
 * page, and typed text must never reach the next person on this browser (B1).
 */
const startedIn = new Map<string, string | undefined>();
const unsentByTenant = new Map<string, string>();
const unsentKey = (userId: string | undefined, tenantId: string | undefined) =>
  JSON.stringify([userId ?? null, tenantId ?? null]);
let signedInAs = getAuthSession().user?.id ?? null;
subscribeToAuthSession((session) => {
  const userId = session.user?.id ?? null;
  if (userId === signedInAs) return; // a token refresh, or a tenant switch, keeps the user
  signedInAs = userId;
  startedIn.clear();
  unsentByTenant.clear();
});

/**
 * Whether a conversation exists in this page only (a launcher tile's new conversation before its
 * first send, or one whose first create failed). The server has no row for it, so nothing keyed
 * by its id is read or written. Read from the store when asked: leaving that state changes the
 * session list, which draws this view again.
 */
const isPageOnly = (id: string | null): boolean =>
  id !== null && getChatState().localOnly?.[id] !== undefined;

function AgentsWorkspace() {
  const { t } = useI18n(['chat']);
  const st = useSpaceT();
  const { id: spaceId, subpath, navigate } = useSpace();
  const sessions = useChatSessions();
  const activeId = useActiveSessionId();
  const unread = useUnreadSessionIds();
  const statuses = useSessionStatuses();
  const refreshStatuses = useRefreshSessionStatuses();
  // The open session while its composer shows Stop. Raises that row to Running at once; the
  // server answers for everything else. Cleared by the reporter's unmount and on every drop.
  const [runningHere, setRunningHere] = useState<string | null>(null);
  const wasRunningHere = useRef(false);
  useEffect(() => {
    // The run just ended here: read the server now instead of at the next tick.
    if (wasRunningHere.current && runningHere === null) refreshStatuses();
    wasRunningHere.current = runningHere !== null;
  }, [runningHere, refreshStatuses]);
  // Stop's cancel has its answer: the server has ended the run, so read it now. The read at
  // the drop above can come back before the cancel does (dev5, 02:43Z: 3.6 s late).
  useEffect(() => onRunStopped(() => refreshStatuses()), [refreshStatuses]);
  const actions = useChatActions();
  const { ready: runtimeReady } = useChatRuntimeStatus();
  const applyDefault = useApplyUiAction();
  const deletePreference = useDeleteSpacePreference(spaceId);
  const [deleteTarget, setDeleteTarget] = useState<{
    id: string;
    title: string;
  } | null>(null);
  const conversation = useRef<HTMLElement>(null);
  // The open session's tabs, set by its results column, used by the other two columns.
  const tabsRef = useRef<SessionTabs | null>(null);
  const sessionFromUrl = subpath.split('/')[0];

  // The layout: widths, the rail and the closed results panels are this browser's, by user and
  // tenant. Pins are one Space preference item.
  const mode = useViewportMode();
  const pins = usePins(spaceId, {
    full: st('SESSIONS.PIN_FULL'),
    failed: st('SESSIONS.PIN_FAILED'),
  });
  const folders = useFolders(spaceId, {
    full: st('SESSIONS.FOLDERS_FULL'),
    failed: st('SESSIONS.FOLDERS_FAILED'),
  });
  // The folder boxes (one at a time), the polite line that says what a move did, and where the
  // focus goes when a box closes or a move is done (the first element that exists, for a moment).
  const [folderDialog, setFolderDialog] = useState<FolderDialog | null>(null);
  const [moveNote, setMoveNote] = useState('');
  const focusAfter = useRef<{ selectors: string[] } | null>(null);
  useEffect(() => {
    const target = focusAfter.current;
    if (!target || folderDialog) return;
    for (const selector of target.selectors) {
      const element = document.querySelector<HTMLElement>(selector);
      if (element) {
        element.focus();
        focusAfter.current = null;
        return;
      }
    }
  });
  const focusLater = (...selectors: string[]) => {
    const target = { selectors: selectors.filter(Boolean) };
    focusAfter.current = target;
    // A target that never shows up (a refused move) must not take the focus much later.
    setTimeout(() => {
      if (focusAfter.current === target) focusAfter.current = null;
    }, 2000);
  };
  const [renameTarget, setRenameTarget] = useState<{
    id: string;
    title: string;
  } | null>(null);
  // The drawer, the sheet and the "new results" marker are kept with the mode (and the session)
  // they were opened in, so a resize or another session shows them closed without an effect.
  const [drawerMode, setDrawerMode] = useState<ViewportMode | null>(null);
  const [drawerFocus, setDrawerFocus] = useState<'search' | 'header' | null>(null);
  const [sheet, setSheet] = useState<{ session: string; mode: ViewportMode } | null>(null);
  // Whether the open session has a search or asset tab. A flag, not a count: a count would draw
  // the whole page again on every tab opened or closed, and the page only asks "any?".
  const [hasTabs, setHasTabs] = useState(false);
  const [marked, setMarked] = useState<{ session: string; mode: ViewportMode } | null>(null);
  const burgerRef = useRef<HTMLButtonElement>(null);
  const resultsToggleRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  // The address decides what is open. A conversation the store kept from an earlier visit (the
  // Agents tile opens the bare address) must not show under it: the person would type into that
  // old conversation instead of starting one. A layout effect, so it runs before the thread's
  // own effects take a first message still waiting to go: that one belongs to the conversation
  // just made (a tenant switch remounts this view), and stays.
  useLayoutEffect(() => {
    const kept = getChatState();
    if (
      !sessionFromUrl &&
      kept.activeSessionId &&
      kept.pendingPrompt?.sessionId !== kept.activeSessionId
    ) {
      actions.clearActiveSession();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    // Agents shows the conversation itself; the side panel stays closed here.
    actions.closeChat();
    void actions.loadSessions();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (sessionFromUrl && sessionFromUrl !== activeId) actions.selectSession(sessionFromUrl);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionFromUrl]);

  const applyAction = (action: UiActionData) => {
    const request = tabRequestOfAction(action);
    const tabs = tabsRef.current;
    if (request && tabs) tabs.open(request);
    else applyDefault(action);
  };

  const showMessage = (tab: ResultsTab) => {
    const messageId = tab.messageIds[tab.messageIds.length - 1];
    if (!messageId) return;
    const node = conversation.current?.querySelector(
      `[data-message-id="${CSS.escape(messageId)}"]`
    );
    node?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  };

  const onConversationClick = (event: React.MouseEvent) => {
    const tabs = tabsRef.current;
    const node = (event.target as Element).closest?.('[data-message-id]');
    const messageId = node?.getAttribute('data-message-id');
    if (!tabs || !messageId) return;
    const ids = tabs.view.byMessage[messageId];
    if (ids?.length) tabs.select(ids[ids.length - 1]);
  };

  const confirmDelete = () => {
    if (!deleteTarget) return;
    const { id } = deleteTarget;
    setDeleteTarget(null);
    // A page-only conversation was never stored: no delete request for its tabs, pin or folder.
    const pageOnly = isPageOnly(id);
    actions.deleteSession(id);
    if (!pageOnly) {
      deletePreference(tabsKey(id)).catch((error: unknown) => {
        // An orphan item is tolerated (R 35); it is never read again.
        logger.warn('[Agents] Could not delete the result tabs of a session', {
          error: String(error),
        });
      });
      // The session leaves the pin item and this browser's closed-panel list with it.
      void pins.prune(id);
      void folders.prune(id);
    }
    if (layout.closedResults.includes(id)) {
      updateLayout({ closedResults: layout.closedResults.filter((x) => x !== id) }, true);
    }
    if (id === activeId) {
      // The store moves to the next conversation on a delete; the address is bare, so none shows.
      actions.clearActiveSession();
      navigate('');
    }
  };

  // No conversation chosen: "New conversation" and the first message start one. The thread
  // mounts only once the server has the session, so the message is sent by the thread
  // (`PendingPromptSender`) or, when the create fails, stays in the box.
  const tenantId = useContext(UserContext)?.tenantId;
  const userId = useAuthUser()?.id;
  const myKey = unsentKey(userId, tenantId);
  const [layout, updateLayout] = useStoredLayout(layoutStorageKey(userId, tenantId));
  // A message that was not sent comes back in its own start box, marked as not sent.
  const [draft, setDraft] = useState(() => unsentByTenant.get(myKey) ?? '');
  const [notSent, setNotSent] = useState(() => unsentByTenant.has(myKey));
  const [starting, setStarting] = useState(false);
  const startingRef = useRef(false);
  const [startFailed, setStartFailed] = useState(false);
  // A conversation a start made under another tenant is not this tenant's to show (N2).
  const otherTenant = (id: string) => startedIn.has(id) && startedIn.get(id) !== tenantId;
  const shownActiveId = activeId && !otherTenant(activeId) ? activeId : null;
  const showStart = !shownActiveId || starting;
  // A page-only conversation has no server row: its results tabs are neither read nor written.
  const activeLocal = isPageOnly(shownActiveId);

  // A folder the next conversation is started in (the folder menu's "New conversation in this
  // folder"); the start screen shows it as a chip. The list's "New" starts in no folder.
  const [startFolder, setStartFolder] = useState<string | null>(null);
  const startFolderName = folders.folders.find((x) => x.id === startFolder)?.name ?? null;

  // Opening a conversation unfolds its folder once: when the open conversation changes (and the
  // folders are read), not on every render, so a fold by hand afterwards is kept.
  const unfoldedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!shownActiveId) {
      unfoldedFor.current = null;
      return;
    }
    if (!folders.ready || unfoldedFor.current === shownActiveId) return;
    unfoldedFor.current = shownActiveId;
    const folder = folders.folders.find((x) => x.chats.includes(shownActiveId));
    if (folder && layout.closedFolders.includes(folder.id)) {
      updateLayout({ closedFolders: layout.closedFolders.filter((x) => x !== folder.id) }, true);
    }
    // Only a change of the open conversation (or the folders arriving) unfolds.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shownActiveId, folders.ready]);

  // shortcut: no cleanup of ids of conversations deleted elsewhere. The chat store also says
  // "loaded" after a FAILED list read, so a cleanup could not tell a short list from the server's
  // and could drop filed conversations. Such ids show nothing and count toward the 250 until the
  // folder is deleted; add a cleanup when the store reports a successful read apart.

  // A first message the create made room for, parked in the store until the new thread sends
  // it (see `reclaim` below).
  const parked = useRef<{
    sessionId: string;
    text: string;
    release: () => void;
  } | null>(null);

  // Another person signed in while this view stayed up: nothing typed before is theirs (B1).
  const shownFor = useRef(userId);
  useEffect(() => {
    if (shownFor.current === userId) return;
    shownFor.current = userId;
    parked.current?.release();
    parked.current = null;
    setDraft('');
    setNotSent(false);
    setStartFailed(false);
  }, [userId]);

  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    unsentByTenant.delete(myKey);
    return () => {
      mounted.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A first message the create made room for, parked in the store until the new thread sends
  // it. Until then nothing else may clear it unseen (N-a): a tenant switch (its drain calls
  // `reclaimRef`), "New conversation", or leaving Agents takes it back as not sent.
  const reclaim = (leaving: boolean) => {
    const p = parked.current;
    if (!p) return;
    parked.current = null;
    p.release();
    // Sent already: the thread took it while its conversation was the open one.
    if (getChatState().pendingPrompt?.sessionId !== p.sessionId) return;
    actions.takePendingPrompt(p.sessionId);
    if (leaving || !mounted.current) {
      unsentByTenant.set(myKey, p.text);
      return;
    }
    setDraft(p.text);
    setNotSent(true);
    if (getChatState().activeSessionId === p.sessionId) {
      actions.clearActiveSession();
      navigate('');
    }
  };
  const reclaimRef = useRef(reclaim);
  useLayoutEffect(() => {
    reclaimRef.current = reclaim;
  });
  // The person opened another conversation before the thread sent it: back to not sent.
  useEffect(() => {
    if (parked.current && activeId !== parked.current.sessionId) reclaimRef.current(false);
  }, [activeId]);

  // Leaving Agents with a message marked as not sent keeps it for the next visit.
  const unsent = useRef({ notSent, draft });
  useLayoutEffect(() => {
    unsent.current = { notSent, draft };
  });
  useEffect(
    () => () => {
      reclaimRef.current(true);
      const { notSent: kept, draft: text } = unsent.current;
      if (kept && text.trim()) unsentByTenant.set(myKey, text);
    },
    [myKey]
  );

  const newConversation = () => {
    if (!shownActiveId) return; // already on the start box (a second click is a no-op)
    if (parked.current) {
      reclaim(false); // back to the box, with the message that was still waiting to go
      if (!getChatState().activeSessionId) return;
    }
    actions.clearActiveSession();
    navigate('');
  };

  const startConversation = async (mentions: ResolvedReference[] = []) => {
    const text = draft.trim();
    // A ref, not the state: two submits in one tick both see `starting` false.
    if (!text || startingRef.current) return;
    startingRef.current = true;
    setStarting(true);
    setStartFailed(false);
    setNotSent(false);
    const startTenant = tenantId;
    const startKey = myKey;
    // The folder shown on the chip when the send began (null if it is gone or never chosen).
    const startedInFolder = startFolderName === null ? null : startFolder;
    const startChanges = tenantChangeState().completed;
    // Tenant-bound work: a tenant switch waits for the create, so it never goes out under the
    // next tenant's token.
    let finish!: () => void;
    const finished = new Promise<void>((resolve) => (finish = resolve));
    const unregister = registerInFlightWork(() => finished);
    try {
      // Always a new session (`createSession`), never a write into an older one. The `#`
      // mentions of the box go with the first run.
      const pending =
        mentions.length > 0
          ? actions.startConversation(text, { mentions })
          : actions.startConversation(text);
      // `startConversation` makes the session (and selects it) before its first await.
      const sessionId = getChatState().activeSessionId;
      if (sessionId) startedIn.set(sessionId, startTenant);
      const started = await pending;
      const tenant = tenantChangeState();
      const sameTenant = !tenant.running && tenant.completed === startChanges;
      const stillOurs =
        sessionId !== null && sameTenant && getChatState().activeSessionId === sessionId;
      if (started && stillOurs) {
        actions.closeChat(); // it opens the side panel, which Agents does not show
        setDraft('');
        // Into the chosen folder once the server has the conversation. A refused add leaves it
        // in the day groups and the hook says so.
        if (startedInFolder) void folders.file(sessionId, startedInFolder);
        setStartFolder(null);
        navigate(sessionId);
        // Until the thread sends it, a tenant switch takes the message back first: its drain
        // runs before the switch clears the active session (and the parked message with it).
        const release = registerInFlightWork(async () => reclaimRef.current(false));
        parked.current = { sessionId, text, release };
      } else if (!started) {
        // The session the server never made goes from the list; the message stays here.
        if (stillOurs) actions.clearActiveSession();
        actions.setSessions(getChatState().sessions.filter((s) => s.id !== sessionId));
        if (mounted.current) setStartFailed(true);
        else unsentByTenant.set(startKey, text);
      } else {
        // Made, but the person opened another conversation or the tenant is switching: the
        // thread would send the message unseen when that conversation is opened. Take it back
        // and show it as not sent (N1). The empty conversation stays.
        if (sessionId) actions.takePendingPrompt(sessionId);
        if (getChatState().activeSessionId === sessionId) {
          // Still on it, but a switch runs: back to the box, where the text is.
          actions.clearActiveSession();
          if (mounted.current) navigate('');
        }
        if (mounted.current) setNotSent(true);
        else unsentByTenant.set(startKey, text);
      }
    } finally {
      unregister();
      finish();
      startingRef.current = false;
      setStarting(false);
    }
  };

  const startBox = (
    <StartScreen
      value={draft}
      onValueChange={setDraft}
      // The box hands over the text it holds; `startConversation` reads the same `draft`.
      send={(_text, mentions) => void startConversation(mentions)}
      busy={starting}
      folderName={startFolderName ?? undefined}
      onClearFolder={() => setStartFolder(null)}
      notice={
        startFailed ? (
          <p role="alert" className="text-sm text-status-error-text">
            {st('START.FAILED')}
          </p>
        ) : notSent ? (
          <p role="alert" className="text-sm text-status-warning-text">
            {st('START.NOT_SENT')}
          </p>
        ) : null
      }
    />
  );

  const conversationView = showStart ? (
    startBox
  ) : (
    <>
      {notSent && draft.trim() && (
        <div
          role="alert"
          className="flex items-center justify-between gap-2 border-b border-[var(--surface-border)] px-4 py-2 text-sm text-status-warning-text"
        >
          <span>{st('START.NOT_SENT')}</span>
          <Button variant="secondary" size="sm" onPress={newConversation}>
            {st('START.BACK_TO_MESSAGE')}
          </Button>
        </div>
      )}
      <AssistantChatView onApplyAction={applyAction} />
    </>
  );

  // ---- layout -------------------------------------------------------------------------------
  const wide = mode === 'wide';
  const phone = mode === 'phone';
  // Wide windows keep the person's choice; 768 to 1279 px always show the rail.
  const rail = wide ? layout.rail : mode === 'compact';
  const listed: ListedSession[] = sessions
    .filter((s) => !otherTenant(s.id))
    .map((s) => ({
      id: s.id,
      title: s.title || t('chat:SESSIONS.NEW'),
      updatedAt: s.updatedAt,
    }));
  const statusOf = (id: string) => rowStatus(statuses.get(id) ?? 'idle', runningHere === id);
  const activeListed = listed.find((s) => s.id === shownActiveId);
  const sessionsWidth = clampSessionsWidth(layout.sessionsWidth);
  // What the panels left of the results take, with the gaps and the conversation's 360 px; the
  // results panel (and its handle) never get more than what is left of the window.
  const reserved = (rail ? SESSIONS_WIDTH.rail : sessionsWidth) + 376;
  const resultsMax = Math.max(
    RESULTS_WIDTH.min,
    Math.min(maxResultsWidth(window.innerWidth), window.innerWidth - 16 - reserved)
  );
  const resultsWidth = Math.min(
    clampResultsWidth(layout.resultsWidth, window.innerWidth),
    resultsMax
  );

  // A mode change closes the drawer, the sheet and the marker: they were opened in another mode,
  // and coming back to that mode must not bring them back. (State adjusted while rendering.)
  const [seenMode, setSeenMode] = useState(mode);
  if (seenMode !== mode) {
    setSeenMode(mode);
    setDrawerMode(null);
    setSheet(null);
    setMarked(null);
  }

  // The results panel. Wide: open while the session has tabs, unless the person closed it for
  // this session (kept in this browser). Narrower: a sheet that opens only when asked, because a
  // sheet takes the screen and must not appear under someone who is reading or typing.
  // The panel is there whenever a session is open: its Activity and Generated tabs always are.
  // In a wide window it opens by itself only for a search or asset tab (`hasTabs`).
  const sessionOpen = shownActiveId !== null && !showStart;
  const closedHere = shownActiveId !== null && layout.closedResults.includes(shownActiveId);
  const here = (s: { session: string; mode: ViewportMode } | null) =>
    s !== null && s.session === shownActiveId && s.mode === mode;
  const sheetOpen = !wide && here(sheet);
  const newResults = !wide && here(marked);
  const [asked, setAsked] = useState<string | null>(null);
  // What a step in the thread can link to: the open session's call-to-tab map, read through a ref
  // and made new when the links change, so the steps draw again.
  const stepsRef = useRef<StepsBridge>({ links: new Map(), open: () => undefined });
  const [stepsKey, setStepsKey] = useState('');
  const stepResults = useMemo<StepResultsLinks>(
    () => ({
      opener: (callId) => {
        const tabId = stepsRef.current.links.get(callId);
        return tabId ? () => stepsRef.current.open(tabId) : undefined;
      },
    }),
    // A new object when the links change; `stepsKey` is that change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [stepsKey]
  );
  const resultsOpen =
    sessionOpen &&
    (wide
      ? resultsOpenFor({ tabs: hasTabs ? 1 : 0, closedHere, askedHere: asked === shownActiveId })
      : sheetOpen);
  const setResultsOpen = (open: boolean) => {
    if (!shownActiveId) return;
    if (wide) {
      const others = layout.closedResults.filter((x) => x !== shownActiveId);
      setAsked(open ? shownActiveId : null);
      updateLayout({ closedResults: open ? others : [...others, shownActiveId] }, true);
    } else {
      setSheet(open ? { session: shownActiveId, mode } : null);
      if (open) setMarked(null);
    }
  };
  const toggleResults = () => {
    if (sessionOpen) setResultsOpen(!resultsOpen);
  };
  // A tab appeared or changed: a wide window shows the panel again; a narrower one marks the toggle.
  const onResultsActivity = () => {
    if (wide) {
      if (shownActiveId && layout.closedResults.includes(shownActiveId)) setResultsOpen(true);
    } else if (shownActiveId && !sheetOpen) setMarked({ session: shownActiveId, mode });
  };
  const closeResults = () => {
    setResultsOpen(false);
    resultsToggleRef.current?.focus();
  };

  const drawerOpen = !wide && drawerMode === mode;
  const closeDrawer = () => setDrawerMode(null);
  const openDrawer = (focus: 'search' | 'header') => {
    setDrawerFocus(focus);
    setDrawerMode(mode);
  };
  const openSession = (id: string) => {
    closeDrawer();
    setStartFolder(null);
    navigate(id);
  };
  const startNew = () => {
    closeDrawer();
    setStartFolder(null);
    newConversation();
  };
  /** The folder menu's "New conversation in this folder": the start screen with a chip. */
  const startNewIn = (folderId: string) => {
    closeDrawer();
    setStartFolder(folderId);
    newConversation();
  };

  // Shortcuts. Ctrl/Cmd+K is the app's command palette and stays that.
  useGlobalShortcut({
    key: '/',
    description: 'Search conversations',
    handler: () => {
      if (searchRef.current) {
        searchRef.current.focus();
      } else if (drawerOpen) {
        // The drawer is up already: its search box is the one to focus (autoFocus runs on mount only).
        document.querySelector<HTMLInputElement>('[role="dialog"] input[type="search"]')?.focus();
      } else if (wide) {
        // A wide window with the list collapsed to the rail: bring the list back, then focus.
        updateLayout({ rail: false }, true);
        requestAnimationFrame(() => searchRef.current?.focus());
      } else openDrawer('search');
    },
  });
  useGlobalShortcut({
    key: 'o',
    mod: true,
    shift: true,
    allowInInput: true,
    description: 'New conversation',
    handler: () => {
      // Not behind the rename or delete box that is asking something.
      if (!starting && !renameTarget && !deleteTarget && !folderDialog) startNew();
    },
  });
  useGlobalShortcut({
    key: '.',
    mod: true,
    allowInInput: true,
    description: 'Show or hide the results panel',
    handler: toggleResults,
  });

  /** File a conversation (or, with null, take it out) and say so; menu and drag both come here. */
  const fileConversation = (sessionId: string, folderId: string | null) => {
    // A page-only conversation is not stored anywhere yet: it is filed after its first send.
    if (isPageOnly(sessionId)) return;
    const title = listed.find((s) => s.id === sessionId)?.title ?? '';
    const folder = folders.folders.find((x) => x.id === folderId);
    // The row, or (a row inside a folded folder is not listed) the folder's header, has the focus.
    focusLater(
      `[data-nav="s:${CSS.escape(sessionId)}"]`,
      folderId ? `[data-nav="f:${CSS.escape(folderId)}"]` : ''
    );
    // The same check the stored change makes: a refusal (a cap, "already there") says nothing.
    if (moveConversation(folders.folders, sessionId, folderId).ok) {
      setMoveNote(
        folder
          ? st('SESSIONS.MOVED', { title, folder: folder.name })
          : st('SESSIONS.MOVED_OUT', { title })
      );
    }
    void folders.file(sessionId, folderId);
  };

  const nameProblem = (change: ReturnType<typeof addFolder>) =>
    !change.ok && NAME_PROBLEMS.has(change.error) ? change.error : null;

  const closeFolderDialog = (...selectors: string[]) => {
    if (selectors.length) focusLater(...selectors);
    setFolderDialog(null);
  };

  const confirmDeleteFolder = (id: string) => {
    setFolderDialog(null);
    focusLater('[data-nav][tabindex="0"]');
    void folders.remove(id);
    // The fold entry of a folder that is gone leaves this browser's layout with it.
    if (layout.closedFolders.includes(id)) {
      updateLayout({ closedFolders: layout.closedFolders.filter((x) => x !== id) }, true);
    }
  };

  const list = (variant: 'full' | 'rail', inDrawer = false) => (
    <SessionList
      variant={variant}
      label={t('chat:SESSIONS.TITLE')}
      sessions={listed}
      activeId={shownActiveId}
      statusOf={statusOf}
      unread={unread}
      pins={pins.ids}
      canPin={pins.ready}
      newDisabled={starting}
      onOpen={openSession}
      onNew={startNew}
      onRename={(id, title) => setRenameTarget({ id, title })}
      onDelete={(id, title) => setDeleteTarget({ id, title })}
      // Pins of sessions that no longer exist do not count toward the cap, and leave the item.
      onTogglePin={(id) => {
        // A page-only conversation is not stored anywhere yet: it is pinned after its first send.
        if (isPageOnly(id)) return;
        void pins.toggle(id, new Set(sessions.map((s) => s.id)));
      }}
      widthButton={inDrawer ? 'close' : variant === 'rail' ? 'expand' : 'collapse'}
      onToggleWidth={() => {
        if (inDrawer) closeDrawer();
        else if (variant === 'rail' && !wide) openDrawer('header');
        else updateLayout({ rail: !layout.rail }, true);
      }}
      searchRef={inDrawer ? undefined : searchRef}
      focusOnMount={inDrawer ? drawerFocus : null}
      folderList={{
        folders: folders.folders,
        unreadable: folders.unreadable,
        closed: layout.closedFolders,
        onToggleFold: (id) =>
          updateLayout(
            {
              closedFolders: layout.closedFolders.includes(id)
                ? layout.closedFolders.filter((x) => x !== id)
                : [...layout.closedFolders, id],
            },
            true
          ),
        canEdit: folders.ready,
        onStartOver: () => setFolderDialog({ kind: 'startover' }),
        onCreate: () => setFolderDialog({ kind: 'create' }),
        onRenameFolder: (id, name) => setFolderDialog({ kind: 'rename', id, name }),
        onDeleteFolder: (id, name) => {
          const filed = folders.folders.find((x) => x.id === id)?.chats ?? [];
          const known = new Set(sessions.map((s) => s.id));
          setFolderDialog({
            kind: 'delete',
            id,
            name,
            count: filed.filter((c) => known.has(c)).length,
          });
        },
        onShiftFolder: (id, step) => void folders.shift(id, step),
        onNewInFolder: startNewIn,
        onMoveToFolder: (id, title) => {
          // A page-only conversation is not stored anywhere yet: it is filed after its first send.
          if (isPageOnly(id)) return;
          setFolderDialog({ kind: 'move', sessionId: id, title });
        },
        onRemoveFromFolder: (id) => fileConversation(id, null),
      }}
    />
  );

  const renderHeader = (copyMarkdown?: () => void) => (
    <ConversationHeader
      onCopyMarkdown={activeListed ? copyMarkdown : undefined}
      title={activeListed?.title ?? st('SESSIONS.NEW_CONVERSATION')}
      status={activeListed ? statusOf(activeListed.id) : null}
      onBurger={phone ? () => openDrawer('header') : undefined}
      burgerRef={burgerRef}
      onRename={
        activeListed
          ? () =>
              setRenameTarget({
                id: activeListed.id,
                title: activeListed.title,
              })
          : undefined
      }
      onDelete={
        activeListed
          ? () =>
              setDeleteTarget({
                id: activeListed.id,
                title: activeListed.title,
              })
          : undefined
      }
      resultsAvailable={sessionOpen}
      resultsOpen={resultsOpen}
      resultsHasNew={newResults}
      onToggleResults={toggleResults}
      toggleRef={resultsToggleRef}
    />
  );

  const submitRename = (title: string) => {
    const target = renameTarget;
    setRenameTarget(null);
    if (!target || title === target.title) return;
    actions.renameSession(target.id, title);
  };

  return (
    <div className="flex min-h-0 flex-1 p-2 pt-0" data-mode={mode}>
      {!phone && (
        <>
          <div
            className={`${PANEL} flex min-h-0 shrink-0 flex-col overflow-hidden`}
            style={{ width: rail ? SESSIONS_WIDTH.rail : sessionsWidth }}
            data-panel="sessions"
          >
            {wide && !rail ? (
              // Mouse drag is for the open list in a wide window; the rail, the phone drawer and
              // the keyboard use the row menu.
              <FolderDrag
                disabled={!folders.ready}
                titleOf={(id) => listed.find((s) => s.id === id)?.title ?? ''}
                onDrop={(sessionId, drop) =>
                  fileConversation(sessionId, drop.kind === 'folder' ? drop.folderId : null)
                }
              >
                {list('full')}
              </FolderDrag>
            ) : (
              list(rail ? 'rail' : 'full')
            )}
          </div>
          {wide && !rail ? (
            <ResizeHandle
              label={st('SESSIONS.RESIZE')}
              value={sessionsWidth}
              min={SESSIONS_WIDTH.min}
              max={SESSIONS_WIDTH.max}
              grows="right"
              onChange={(width, done) => updateLayout({ sessionsWidth: width }, done)}
              onReset={() => updateLayout({ sessionsWidth: SESSIONS_WIDTH.initial }, true)}
            />
          ) : (
            <div className="w-2 shrink-0" aria-hidden="true" />
          )}
        </>
      )}
      <ModalOverlay
        isOpen={drawerOpen}
        onOpenChange={(open) => {
          if (!open) closeDrawer();
        }}
        isDismissable
        className={({ isEntering, isExiting }) =>
          `fixed inset-0 z-50 bg-overlay-backdrop ${isEntering ? 'animate-in fade-in duration-150' : ''} ${isExiting ? 'animate-out fade-out duration-150' : ''} motion-reduce:animate-none`
        }
      >
        <Modal
          className={({ isEntering, isExiting }) =>
            `fixed inset-y-0 left-0 w-[min(86vw,20rem)] ${isEntering ? 'animate-in slide-in-from-left duration-150' : ''} ${isExiting ? 'animate-out slide-out-to-left duration-150' : ''} motion-reduce:animate-none`
          }
        >
          <RacDialog
            aria-label={t('chat:SESSIONS.TITLE')}
            className={`${SHEET} m-2 flex h-[calc(100%-1rem)] flex-col overflow-hidden outline-none`}
          >
            {list('full', true)}
          </RacDialog>
        </Modal>
      </ModalOverlay>
      <FeatureErrorBoundary feature="AgentsConversation">
        {/* The start box needs no runtime, so it always draws in the second tree: when the runtime
            turns ready while the person types, a swap of trees would make the text box anew
            (caret at 0) and the rest of the text would go in front. */}
        {runtimeReady && !showStart ? (
          <ChatRuntimeBoundary
            fallback={
              <div className="flex flex-1 items-center justify-center" aria-busy="true">
                <Spinner size="md" />
              </div>
            }
          >
            <main
              ref={conversation}
              onClick={onConversationClick}
              className={`${PANEL} flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden`}
              aria-label={st('PANEL.CONVERSATION')}
            >
              <CopyMarkdownHost title={activeListed?.title ?? ''}>{renderHeader}</CopyMarkdownHost>
              <StepResultsContext.Provider value={stepResults}>
                {conversationView}
              </StepResultsContext.Provider>
            </main>
            {shownActiveId && !showStart && (
              <ComposerRunningReporter
                key={`running:${shownActiveId}`}
                sessionId={shownActiveId}
                onChange={setRunningHere}
              />
            )}
            {shownActiveId && !showStart && !activeLocal && (
              <SessionResults
                key={shownActiveId}
                spaceId={spaceId}
                sessionId={shownActiveId}
                tabsRef={tabsRef}
                onSelect={showMessage}
                mode={mode}
                open={resultsOpen}
                width={resultsWidth}
                maxWidth={resultsMax}
                reserved={reserved}
                onWidth={(width, done) => updateLayout({ resultsWidth: width }, done)}
                onResetWidth={() => updateLayout({ resultsWidth: RESULTS_WIDTH.initial }, true)}
                onClose={closeResults}
                onHasTabs={setHasTabs}
                onActivity={onResultsActivity}
                running={runningHere === shownActiveId}
                onOpenPanel={() => setResultsOpen(true)}
                stepsRef={stepsRef}
                onStepsChange={setStepsKey}
              />
            )}
          </ChatRuntimeBoundary>
        ) : (
          <main
            className={`${PANEL} flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden`}
            aria-label={st('PANEL.CONVERSATION')}
          >
            {renderHeader()}
            {conversationView}
          </main>
        )}
      </FeatureErrorBoundary>
      <Dialog
        isOpen={renameTarget !== null}
        onClose={() => setRenameTarget(null)}
        size="sm"
        aria-label={st('SESSIONS.RENAME')}
      >
        <RenameForm
          key={renameTarget?.id ?? ''}
          title={renameTarget?.title ?? ''}
          onSubmit={submitRename}
          onCancel={() => setRenameTarget(null)}
        />
      </Dialog>
      <Dialog
        isOpen={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        size="sm"
        aria-label={st('SESSIONS.DELETE')}
      >
        <div className="space-y-4">
          <p className="truncate text-sm font-semibold text-[var(--color-text)]">
            {deleteTarget?.title}
          </p>
          <p className="text-sm text-[var(--color-text-secondary)]">
            {st('SESSIONS.DELETE_CONFIRM')}
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" size="sm" onPress={() => setDeleteTarget(null)}>
              {st('SESSIONS.CANCEL')}
            </Button>
            <Button variant="danger" size="sm" onPress={confirmDelete}>
              {st('SESSIONS.DELETE_ACTION')}
            </Button>
          </div>
        </div>
      </Dialog>
      <div role="status" aria-live="polite" data-move-note className="sr-only">
        {moveNote}
      </div>
      {folderDialog?.kind === 'create' && (
        <FolderNameDialog
          title={st('SESSIONS.NEW_FOLDER')}
          action={st(
            folderDialog.chatId ? 'SESSIONS.FOLDER_CREATE_MOVE' : 'SESSIONS.FOLDER_CREATE'
          )}
          validate={(name) =>
            nameProblem(addFolder(folders.folders, 'f-check', name, folderDialog.chatId))
          }
          onSubmit={(name) => {
            const { chatId, chatTitle } = folderDialog;
            const id = newFolderId(new Set(folders.folders.map((x) => x.id)));
            const made = addFolder(folders.folders, id, name, chatId);
            setFolderDialog(null);
            if (chatId && made.ok) {
              setMoveNote(
                st('SESSIONS.MOVED', { title: chatTitle ?? '', folder: made.folders[0].name })
              );
              focusLater(
                `[data-nav="s:${CSS.escape(chatId)}"]`,
                `[data-nav="f:${CSS.escape(id)}"]`
              );
            } else focusLater(`[data-nav="f:${CSS.escape(id)}"]`);
            void folders.create(name, chatId, id);
          }}
          onClose={() =>
            closeFolderDialog(
              folderDialog.chatId
                ? `[data-session-menu="${CSS.escape(folderDialog.chatId)}"]`
                : '[data-nav="new"]'
            )
          }
        />
      )}
      {folderDialog?.kind === 'rename' && (
        <FolderNameDialog
          title={st('SESSIONS.FOLDER_RENAME')}
          action={st('SESSIONS.RENAME_ACTION')}
          initial={folderDialog.name}
          validate={(name) => nameProblem(renameFolder(folders.folders, folderDialog.id, name))}
          onSubmit={(name) => {
            const { id } = folderDialog;
            closeFolderDialog(`[data-nav="f:${CSS.escape(id)}"]`);
            void folders.rename(id, name);
          }}
          onClose={() => closeFolderDialog(`[data-nav="f:${CSS.escape(folderDialog.id)}"]`)}
        />
      )}
      {folderDialog?.kind === 'delete' && (
        <FolderConfirmDialog
          title={st('SESSIONS.FOLDER_DELETE')}
          text={
            folderDialog.count > 0
              ? st('SESSIONS.FOLDER_DELETE_TEXT', {
                  name: folderDialog.name,
                  count: folderDialog.count,
                })
              : st('SESSIONS.FOLDER_DELETE_EMPTY', { name: folderDialog.name })
          }
          action={st('SESSIONS.FOLDER_DELETE')}
          danger
          onConfirm={() => confirmDeleteFolder(folderDialog.id)}
          onClose={() => closeFolderDialog(`[data-nav="f:${CSS.escape(folderDialog.id)}"]`)}
        />
      )}
      {folderDialog?.kind === 'startover' && (
        <FolderConfirmDialog
          title={st('SESSIONS.START_OVER_TITLE')}
          text={st('SESSIONS.START_OVER_TEXT')}
          action={st('SESSIONS.START_OVER')}
          onConfirm={() => {
            closeFolderDialog();
            void folders.startOver();
          }}
          onClose={() => closeFolderDialog()}
        />
      )}
      {folderDialog?.kind === 'move' && (
        <FolderPicker
          title={folderDialog.title}
          folders={folders.folders}
          currentId={
            folders.folders.find((x) => x.chats.includes(folderDialog.sessionId))?.id ?? null
          }
          onPick={(folderId) => {
            const { sessionId } = folderDialog;
            setFolderDialog(null);
            fileConversation(sessionId, folderId);
          }}
          onNewFolder={() =>
            setFolderDialog({
              kind: 'create',
              chatId: folderDialog.sessionId,
              chatTitle: folderDialog.title,
            })
          }
          onClose={() =>
            closeFolderDialog(`[data-session-menu="${CSS.escape(folderDialog.sessionId)}"]`)
          }
        />
      )}
    </div>
  );
}

/**
 * One session's results, keyed by session so its tab state starts fresh on a switch. While it
 * is mounted it handles the `results_refine` page tool.
 */
function SessionResults({
  spaceId,
  sessionId,
  tabsRef,
  onSelect,
  mode,
  open,
  width,
  maxWidth,
  reserved,
  onWidth,
  onResetWidth,
  onClose,
  onHasTabs,
  onActivity,
  running,
  onOpenPanel,
  stepsRef,
  onStepsChange,
}: {
  spaceId: string;
  sessionId: string;
  tabsRef: RefObject<SessionTabs | null>;
  onSelect: (tab: ResultsTab) => void;
  mode: ViewportMode;
  open: boolean;
  width: number;
  maxWidth: number;
  /** Width the sessions panel, the gaps and the conversation's minimum take. */
  reserved: number;
  onWidth: (width: number, done: boolean) => void;
  onResetWidth: () => void;
  onClose: () => void;
  /** Whether the session has a search or asset tab now (false while they load). */
  onHasTabs: (has: boolean) => void;
  /** A tab appeared, or another became the active one, after the first read. */
  onActivity: () => void;
  /** The session's reply is running (its row reads Running). */
  running: boolean;
  /** Show the panel: a step's "N results" link was pressed while it was shut. */
  onOpenPanel: () => void;
  /** Where the thread's steps find their results link; written here, read by the steps. */
  stepsRef: RefObject<StepsBridge>;
  /** Called when what the steps can link to changed, so they draw again. */
  onStepsChange: (key: string) => void;
}) {
  const st = useSpaceT();
  const { history, ready } = useThreadHistory();
  const tabs = useSessionTabs(spaceId, sessionId, history, ready);
  const latest = useRef({ tabs, history });
  // A fixed tab the person chose holds only while the same search or asset tab is active: a
  // new tab, or one the agent focuses, takes the panel over.
  const activeId = tabs.view.active?.id ?? null;
  const [choice, setChoice] = useState<{ tab: FixedTab; activeId: string | null } | null>(null);
  const fixed = choice && choice.activeId === activeId ? choice.tab : null;
  const setFixed = (tab: FixedTab | null) => setChoice(tab ? { tab, activeId } : null);
  const activity = useMemo(() => activityOf(history, running), [history, running]);
  const links = useMemo(() => stepLinks(history, tabs.view.all), [history, tabs.view.all]);
  const tabOf = (callId: string) => links.get(callId);
  const openTab = (tabId: string) => {
    const { tabs: current } = latest.current;
    setFixed(null);
    current.select(tabId);
    const tab = current.view.all.find((x) => x.id === tabId);
    if (tab) onSelect(tab);
    onOpenPanel();
  };
  const linksKey = [...links].map(([call, tab]) => `${call}>${tab}`).join(',');
  const openTabRef = useRef(openTab);
  useLayoutEffect(() => {
    openTabRef.current = openTab;
  });
  useEffect(() => {
    stepsRef.current = { links, open: (tabId) => openTabRef.current(tabId) };
    onStepsChange(linksKey);
    // `links` is rebuilt with its content (`linksKey`); `onStepsChange` is a state setter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linksKey]);
  useEffect(
    () => () => {
      stepsRef.current = { links: new Map(), open: () => undefined };
      onStepsChange('');
    },
    [stepsRef, onStepsChange]
  );

  const has = !tabs.loading && tabs.view.visible.length + tabs.view.overflow.length > 0;
  useEffect(() => {
    onHasTabs(has);
  }, [has, onHasTabs]);
  useEffect(() => () => onHasTabs(false), [onHasTabs]);

  // After the first read, a tab that is new or becomes the active one is "activity".
  const seen = useRef<{ ids: Set<string>; active: string | null } | null>(null);
  useEffect(() => {
    if (tabs.loading) return;
    const ids = new Set(tabs.view.all.map((x) => x.id));
    const before = seen.current;
    seen.current = { ids, active: activeId };
    if (!before) return;
    const grew = [...ids].some((id) => !before.ids.has(id));
    if (grew || (activeId !== null && activeId !== before.active)) onActivity();
    // `onActivity` changes every render; only the tabs matter here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabs.loading, tabs.view.all, activeId]);

  useLayoutEffect(() => {
    latest.current = { tabs, history };
    tabsRef.current = tabs;
  });
  useEffect(
    () => () => {
      if (tabsRef.current === latest.current.tabs) tabsRef.current = null;
    },
    [tabsRef]
  );

  useEffect(
    () =>
      useFrontendToolRegistry.getState().register({
        // shortcut: the registry passes only the call id, not the session whose run made the
        // call, so a call from a run still streaming in another session is answered against
        // the open session's tabs. Its binding names a tab id that session does not have, so
        // there it opens a new tab. Upgrade when the registry passes the session id.
        results_refine: async (args, { toolCallId }) =>
          latest.current.tabs.refine(args, toolCallId),
      }),
    []
  );

  const body = (
    <ResultsArea
      tabs={tabs}
      onSelect={onSelect}
      fixed={fixed}
      onFixed={setFixed}
      activity={activity}
      tabOf={tabOf}
    />
  );

  if (mode === 'wide') {
    if (!open) return null;
    return (
      <>
        <ResizeHandle
          label={st('PANEL.RESIZE_RESULTS')}
          value={width}
          min={RESULTS_WIDTH.min}
          max={maxWidth}
          grows="left"
          onChange={onWidth}
          onReset={onResetWidth}
        />
        <aside
          aria-label={st('RESULTS.LABEL')}
          data-panel="results"
          className={`${PANEL} flex min-h-0 shrink-0 flex-col overflow-hidden`}
          // Never so wide that the conversation drops under 360 px; the same limit is the handle's max.
          style={{ width, maxWidth: `calc(100% - ${reserved}px)` }}
          onKeyDown={(event) => {
            if (event.key === 'Escape' && !event.defaultPrevented) {
              event.stopPropagation();
              onClose();
            }
          }}
        >
          <ResultsPanelFrame onClose={onClose}>{body}</ResultsPanelFrame>
        </aside>
      </>
    );
  }

  return (
    <ModalOverlay
      isOpen={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      isDismissable
      className={({ isEntering, isExiting }) =>
        `fixed inset-0 z-50 bg-overlay-backdrop ${isEntering ? 'animate-in fade-in duration-150' : ''} ${isExiting ? 'animate-out fade-out duration-150' : ''} motion-reduce:animate-none`
      }
    >
      <Modal
        className={({ isEntering, isExiting }) =>
          `fixed inset-y-0 right-0 ${mode === 'phone' ? 'w-full' : 'w-[min(86vw,30rem)]'} ${isEntering ? 'animate-in slide-in-from-right duration-150' : ''} ${isExiting ? 'animate-out slide-out-to-right duration-150' : ''} motion-reduce:animate-none`
        }
      >
        <RacDialog
          aria-label={st('RESULTS.LABEL')}
          data-panel="results"
          className={`${SHEET} flex h-full flex-col overflow-hidden outline-none ${mode === 'phone' ? 'rounded-none' : 'm-2 h-[calc(100%-1rem)]'}`}
        >
          <ResultsPanelFrame onClose={onClose} back={mode === 'phone'}>
            {body}
          </ResultsPanelFrame>
        </RacDialog>
      </Modal>
    </ModalOverlay>
  );
}

/**
 * Gives the title bar its "Copy as markdown": it reads the open thread when pressed (no
 * subscription), so it must render inside the chat runtime boundary.
 */
function CopyMarkdownHost({
  title,
  children,
}: {
  title: string;
  children: (copy: (() => void) | undefined) => ReactNode;
}) {
  const st = useSpaceT();
  const names = { you: st('COPY.YOU'), agent: st('COPY.AGENT') };
  // The selector returns a string, so an unchanged thread is an unchanged value. Where there is
  // no thread (a bare test, no runtime) the catch gives '' and the menu has no such item.
  const markdown = useAuiState((s) => {
    try {
      return threadToMarkdown(title, s.thread.messages as never, names);
    } catch {
      return '';
    }
  });
  const copy = () => {
    // Inside the promise: a page that is not secure has no `navigator.clipboard`, and that must
    // end in the failure message, not in a throw.
    Promise.resolve()
      .then(() => navigator.clipboard.writeText(markdown))
      .then(() => toast.success(st('COPY.DONE')))
      .catch((error: unknown) => {
        logger.warn('[Agents] Could not copy the conversation', { error: String(error) });
        toast.error(st('COPY.FAILED'));
      });
  };
  return <>{children(markdown ? copy : undefined)}</>;
}

/** The rename box: one field, Enter saves, an empty or unchanged title saves nothing. */
function RenameForm({
  title,
  onSubmit,
  onCancel,
}: {
  title: string;
  onSubmit: (title: string) => void;
  onCancel: () => void;
}) {
  const st = useSpaceT();
  const [value, setValue] = useState(title);
  const trimmed = value.trim();
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (trimmed) onSubmit(trimmed);
      }}
    >
      <label className="block space-y-1.5 text-sm font-semibold text-[var(--color-text)]">
        {st('SESSIONS.RENAME_LABEL')}
        <input
          autoFocus
          value={value}
          maxLength={RENAME_MAX}
          onChange={(e) => setValue(e.target.value)}
          onFocus={(e) => e.currentTarget.select()}
          className="block h-9 w-full rounded-lg border border-[var(--surface-border)] bg-transparent px-3 text-sm font-normal text-[var(--color-text)] outline-none focus:ring-2 focus:ring-[var(--color-primary)]"
        />
      </label>
      <div className="flex justify-end gap-2">
        <Button variant="secondary" size="sm" onPress={onCancel}>
          {st('SESSIONS.CANCEL')}
        </Button>
        <Button type="submit" variant="primary" size="sm" isDisabled={!trimmed}>
          {st('SESSIONS.RENAME_ACTION')}
        </Button>
      </div>
    </form>
  );
}

/**
 * The session list of Agents, in two shapes of one component:
 *
 * - `full`: header (title, collapse or close, "New"), a search box, the groups (Pinned, the
 *   folders, Today, Yesterday, Previous 7 days, and the older ones folded behind "Show N older
 *   sessions"), and a footer with the session count. Each row: title, then status dot,
 *   word and time, an unread dot, and a "..." menu (Rename, Pin, Delete).
 * - `rail`: a column of square tiles, one per session, with the status as a badge and the title
 *   as tooltip and name.
 *
 * Folder headers and rows are ONE list for the keyboard, and that list is one Tab stop. Up and
 * Down, Home and End move between its items, Enter opens a row or folds a folder, F2 renames,
 * Delete asks to delete, Right moves to the item's menu button and Left back. The list only
 * asks: renaming and deleting are the parent's dialogs, pins and folders are the parent's items.
 *
 * What a row says about a session is the parent's word (`statusOf`, `unread`): the server's run
 * state, raised to Running for the open session while its composer shows Stop.
 */
import { useEffect, useId, useMemo, useRef, useState, type Ref } from 'react';
import {
  ChevronDown,
  ChevronRight,
  FolderInput,
  FolderOutput,
  FolderPlus,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  X,
} from 'lucide-react';
import { Button as AriaButton } from 'react-aria-components';
import { useTranslation } from 'react-i18next';
import { Button, MenuItem, SessionListRow, Tooltip } from '@/shared/components/ui/primitives';
import { shortTime } from '@/features/spaces/launcherTime';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import { DragSource, DropZone, type ZoneProps } from './FolderDrag';
import { FolderHeader, FolderTile, type FolderDot } from './FolderHeader';
import { SessionRow } from './SessionRow';
import {
  dayDropId,
  folderDropId,
  layoutRows,
  MAX_FILED,
  MAX_FOLDERS,
  type Folder,
} from './sessionFolders';
import type { GroupId, SessionGroup } from './sessionGroups';
import type { SessionStatus } from './sessionStatus';

export interface ListedSession {
  id: string;
  /** Already resolved: an untitled session carries the "new conversation" label here. */
  title: string;
  updatedAt?: number;
}

/** What the list needs to draw the folders. Only the full list has folders. */
export interface FolderListProps {
  /** The folders to show (the stored ones with the changes still waiting on top). */
  folders: Folder[];
  /** The stored item is not ours: no folders are shown, and "Start over" is offered. */
  unreadable: boolean;
  /** Folder ids folded in this browser. */
  closed: readonly string[];
  onToggleFold: (folderId: string) => void;
  onStartOver: () => void;
  onRenameFolder: (folderId: string, name: string) => void;
  onDeleteFolder: (folderId: string, name: string) => void;
  /** The folders were read: making, renaming, moving and filing are offered. */
  canEdit: boolean;
  /** The "New folder" row. */
  onCreate: () => void;
  onShiftFolder: (folderId: string, step: -1 | 1) => void;
  onNewInFolder: (folderId: string) => void;
  /** The row menu's "Move to folder..." and "Remove from folder". */
  onMoveToFolder: (sessionId: string, title: string) => void;
  onRemoveFromFolder: (sessionId: string) => void;
}

export interface SessionListProps {
  variant: 'full' | 'rail';
  /** The accessible name of the list's landmark. */
  label: string;
  sessions: ListedSession[];
  activeId: string | null;
  statusOf: (sessionId: string) => SessionStatus;
  unread: readonly string[];
  pins: readonly string[];
  /** The pin item was read; pinning is offered only then. */
  canPin: boolean;
  newDisabled?: boolean;
  onOpen: (sessionId: string) => void;
  onNew: () => void;
  onRename: (sessionId: string, title: string) => void;
  onDelete: (sessionId: string, title: string) => void;
  onTogglePin: (sessionId: string) => void;
  /** `full`: the collapse (or, in a drawer, close) button. `rail`: the expand button. */
  onToggleWidth: () => void;
  widthButton: 'collapse' | 'close' | 'expand';
  widthButtonRef?: Ref<HTMLButtonElement>;
  searchRef?: Ref<HTMLInputElement>;
  /** The element to focus when the list appears in a drawer: its search box or its close button. */
  focusOnMount?: 'search' | 'header' | null;
  /** Folders; without it the list is as it was before folders. */
  folderList?: FolderListProps;
  /** Epoch ms; tests pass a fixed day. */
  now?: number;
}

const STATUS_LABEL: Record<SessionStatus, string> = {
  idle: 'STATUS.IDLE',
  running: 'STATUS.RUNNING',
  'needs-input': 'STATUS.NEEDS_INPUT',
  failed: 'STATUS.FAILED',
};

const STATUS_DOT: Record<SessionStatus, string> = {
  idle: 'bg-[var(--color-text-tertiary)]',
  running: 'bg-[var(--color-primary)] animate-pulse motion-reduce:animate-none',
  'needs-input': 'bg-status-warning-text',
  failed: 'bg-status-error-text',
};

const GROUP_LABEL: Record<GroupId, string> = {
  pinned: 'SESSIONS.GROUP_PINNED',
  today: 'SESSIONS.GROUP_TODAY',
  yesterday: 'SESSIONS.GROUP_YESTERDAY',
  week: 'SESSIONS.GROUP_WEEK',
  older: 'SESSIONS.GROUP_OLDER',
};

/** The time, read again every minute so "5 min" and the day groups do not go stale. */
function useNow(fixed: number | undefined): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (fixed !== undefined) return;
    const timer = setInterval(() => setNow(Date.now()), 60 * 1000);
    return () => clearInterval(timer);
  }, [fixed]);
  return fixed ?? now;
}

/**
 * One item of the list's arrow-key order: a conversation, a folder header, or the "Start over"
 * button of the bad-data message. The key can never be a conversation id by itself.
 */
interface NavItem {
  key: string;
  kind: 'session' | 'folder' | 'new' | 'startover';
  id: string;
  title: string;
}

/** A drop place the dragged row is over: a dashed line and a tint. */
const DROP_MARK =
  'data-[drop-over=true]:bg-[var(--color-primary)]/10 data-[drop-over=true]:outline-dashed data-[drop-over=true]:outline-2 data-[drop-over=true]:-outline-offset-2 data-[drop-over=true]:outline-[var(--color-primary)]';

const sessionKey = (id: string) => `s:${id}`;
const folderKey = (id: string) => `f:${id}`;
const navSelector = (key: string) => `[data-nav="${CSS.escape(key)}"]`;
/** The "..." menu button of an item; none for the "New folder" row and "Start over". */
const menuSelector = (item: NavItem) =>
  item.kind === 'folder'
    ? `[data-folder-menu="${CSS.escape(item.id)}"]`
    : item.kind === 'session'
      ? `[data-session-menu="${CSS.escape(item.id)}"]`
      : null;

const NEW_FOLDER_ITEM: NavItem = { key: 'new', kind: 'new', id: '', title: '' };

export function SessionList(props: SessionListProps) {
  const {
    variant,
    label,
    sessions,
    activeId,
    statusOf,
    unread,
    pins,
    canPin,
    newDisabled,
    onOpen,
    onNew,
    onRename,
    onDelete,
    onTogglePin,
    onToggleWidth,
    widthButton,
    widthButtonRef,
    searchRef,
    focusOnMount,
    now,
  } = props;
  const folderCfg = props.folderList;
  const st = useSpaceT();
  const { i18n } = useTranslation();
  const [query, setQuery] = useState('');
  const [showOlder, setShowOlder] = useState(false);
  const [stop, setStop] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchId = useId();
  const listId = useId();
  const clock = useNow(now);
  const searching = query.trim() !== '';

  const storedFolders = folderCfg?.folders;
  const unreadable = folderCfg?.unreadable === true;
  const shownFolders = useMemo(
    () => (storedFolders && !unreadable ? storedFolders : []),
    [storedFolders, unreadable]
  );
  const filedIds = useMemo(
    () => new Set(shownFolders.flatMap((folder) => folder.chats)),
    [shownFolders]
  );
  const closedList = folderCfg?.closed;
  const closedFolders = useMemo(() => new Set(closedList ?? []), [closedList]);
  const layout = useMemo(
    () =>
      layoutRows(sessions, pins, shownFolders, {
        now: clock,
        query,
        closed: closedFolders,
        activeId,
      }),
    [sessions, pins, shownFolders, clock, query, closedFolders, activeId]
  );
  const groups: SessionGroup<ListedSession>[] = [
    ...(layout.pinned.length ? [{ id: 'pinned' as const, sessions: layout.pinned }] : []),
    ...layout.days,
  ];
  // Older sessions fold away only when something newer is listed and nobody is searching: a
  // list of nothing but older sessions, or a search, shows them all.
  // The rail has no button to unfold them, so it lists every session.
  const folds =
    variant === 'full' &&
    !searching &&
    groups.some((g) => g.id !== 'older') &&
    groups.some((g) => g.id === 'older') &&
    // The open session is never hidden behind the fold.
    !groups.find((g) => g.id === 'older')?.sessions.some((s) => s.id === activeId);
  const olderCount = groups.find((g) => g.id === 'older')?.sessions.length ?? 0;
  const shown = groups.filter((g) => !(folds && !showOlder && g.id === 'older'));
  const shownDays = shown.filter((g) => g.id !== 'pinned');

  // The arrow-key order, top to bottom: Start over (when shown), Pinned, each folder's header
  // and, when it is open, its conversations, then the day groups.
  const items: NavItem[] = [];
  const sessionItem = (s: ListedSession): NavItem => ({
    key: sessionKey(s.id),
    kind: 'session',
    id: s.id,
    title: s.title,
  });
  if (variant === 'full' && folderCfg?.unreadable) {
    items.push({ key: 'startover', kind: 'startover', id: '', title: '' });
  }
  layout.pinned.forEach((s) => items.push(sessionItem(s)));
  for (const section of layout.folders) {
    items.push({
      key: folderKey(section.folder.id),
      kind: 'folder',
      id: section.folder.id,
      title: section.folder.name,
    });
    if (section.open) section.sessions.forEach((s) => items.push(sessionItem(s)));
  }
  // The "New folder" row is always there (not while searching or when the folders are unreadable).
  const showNewFolder = variant === 'full' && folderCfg !== undefined && !searching && !unreadable;
  if (showNewFolder) items.push(NEW_FOLDER_ITEM);
  shownDays.forEach((g) => g.sessions.forEach((s) => items.push(sessionItem(s))));
  const keys = items.map((item) => item.key);

  // One Tab stop: the item last focused, else the open session, else the first conversation,
  // else the first item. A header or the "Start over" button is never the first stop by itself.
  const activeKey = activeId ? sessionKey(activeId) : null;
  const tabStop =
    stop && keys.includes(stop)
      ? stop
      : activeKey && keys.includes(activeKey)
        ? activeKey
        : ((items.find((item) => item.kind === 'session') ?? items[0])?.key ?? null);

  const focusItem = (key: string | undefined) => {
    if (key) listRef.current?.querySelector<HTMLElement>(navSelector(key))?.focus();
  };

  const onNavKeyDown = (
    event: {
      key: string;
      preventDefault: () => void;
      continuePropagation: () => void;
    },
    item: NavItem
  ) => {
    const at = keys.indexOf(item.key);
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault();
        focusItem(keys[Math.min(at + 1, keys.length - 1)]);
        break;
      case 'ArrowUp':
        event.preventDefault();
        focusItem(keys[Math.max(at - 1, 0)]);
        break;
      case 'Home':
        event.preventDefault();
        focusItem(keys[0]);
        break;
      case 'End':
        event.preventDefault();
        focusItem(keys[keys.length - 1]);
        break;
      case 'F2':
        if (item.kind === 'session') {
          event.preventDefault();
          onRename(item.id, item.title);
        } else if (item.kind === 'folder') {
          event.preventDefault();
          folderCfg?.onRenameFolder(item.id, item.title);
        } else event.continuePropagation();
        break;
      case 'Delete':
        if (item.kind === 'session') {
          event.preventDefault();
          onDelete(item.id, item.title);
        } else if (item.kind === 'folder') {
          event.preventDefault();
          folderCfg?.onDeleteFolder(item.id, item.title);
        } else event.continuePropagation();
        break;
      case 'ArrowRight':
        if (variant === 'full') {
          event.preventDefault();
          const menu = menuSelector(item);
          if (menu) listRef.current?.querySelector<HTMLElement>(menu)?.focus();
        } else event.continuePropagation();
        break;
      default:
        // React Aria stops a key it was given; the app's shortcuts (Ctrl+K) must still see it.
        event.continuePropagation();
    }
  };

  const widthIcon =
    widthButton === 'expand' ? (
      <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
    ) : widthButton === 'close' ? (
      <X className="h-4 w-4" aria-hidden="true" />
    ) : (
      <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
    );
  const widthLabel = st(
    widthButton === 'expand'
      ? 'SESSIONS.EXPAND'
      : widthButton === 'close'
        ? 'SESSIONS.CLOSE_LIST'
        : 'SESSIONS.COLLAPSE'
  );

  const statusLine = (session: ListedSession, folderName?: string) => {
    const status = statusOf(session.id);
    const time = shortTime(clock, session.updatedAt, i18n.language);
    return (
      <span className="flex items-center gap-1.5">
        <span
          className={`block h-2 w-2 shrink-0 rounded-full ${STATUS_DOT[status]}`}
          data-status={status}
          aria-hidden="true"
        />
        <span className="truncate">
          {st(STATUS_LABEL[status])}
          {time ? ` \u00b7 ${time}` : ''}
          {folderName ? ` \u00b7 ${st('SESSIONS.IN_FOLDER', { name: folderName })}` : ''}
        </span>
      </span>
    );
  };

  const unreadDot = (session: ListedSession) =>
    unread.includes(session.id) ? (
      <span
        className="block h-2 w-2 rounded-full bg-[var(--color-primary)]"
        role="img"
        aria-label={st('STATUS.UNREAD')}
      />
    ) : undefined;

  /** The most urgent thing inside a folded folder: needs input, failed, running, unread. */
  const dotOf = (list: ListedSession[]): FolderDot | null => {
    const statuses = list.map((s) => statusOf(s.id));
    for (const urgent of ['needs-input', 'failed', 'running'] as const) {
      if (statuses.includes(urgent)) return urgent;
    }
    return list.some((s) => unread.includes(s.id)) ? 'unread' : null;
  };

  const newButton =
    variant === 'rail' ? (
      <Tooltip content={st('SESSIONS.NEW_CONVERSATION')} placement="right">
        <Button
          variant="primary"
          size="sm"
          isIconOnly
          onPress={onNew}
          isDisabled={newDisabled}
          aria-label={st('SESSIONS.NEW_CONVERSATION')}
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
        </Button>
      </Tooltip>
    ) : (
      <Button
        variant="primary"
        size="sm"
        onPress={onNew}
        isDisabled={newDisabled}
        aria-label={st('SESSIONS.NEW_CONVERSATION')}
        className="shrink-0 gap-1"
      >
        <Plus className="h-4 w-4" aria-hidden="true" />
        {st('SESSIONS.NEW')}
      </Button>
    );

  const railTile = (session: ListedSession) => {
    const item = sessionItem(session);
    return (
      <div key={session.id} role="listitem">
        <Tooltip content={session.title} placement="right">
          <SessionListRow
            variant="tile"
            title={session.title}
            selected={session.id === activeId}
            onPress={() => onOpen(session.id)}
            excludeFromTabOrder={item.key !== tabStop}
            onFocus={() => setStop(item.key)}
            onKeyDown={(e) => onNavKeyDown(e, item)}
            data-session-row={session.id}
            data-nav={item.key}
            trailing={
              <span
                className={`block h-2.5 w-2.5 rounded-full border border-[var(--surface-border)] ${STATUS_DOT[statusOf(session.id)]}`}
                data-status={statusOf(session.id)}
                role="img"
                aria-label={st(STATUS_LABEL[statusOf(session.id)])}
              />
            }
          />
        </Tooltip>
      </div>
    );
  };

  if (variant === 'rail') {
    return (
      <nav aria-label={label} className="flex min-h-0 flex-1 flex-col items-center gap-2 py-2">
        <Tooltip content={widthLabel} placement="right">
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            ref={widthButtonRef}
            onPress={onToggleWidth}
            aria-label={widthLabel}
          >
            {widthIcon}
          </Button>
        </Tooltip>
        {newButton}
        <div
          ref={listRef}
          role="list"
          className="flex min-h-0 w-full flex-1 flex-col items-center gap-1 overflow-y-auto overflow-x-hidden px-2 pb-16 scrollbar-thin"
        >
          {items.length === 0 && (
            <p className="sr-only">{st(searching ? 'SESSIONS.NO_MATCH' : 'SESSIONS.EMPTY')}</p>
          )}
          {layout.pinned.map(railTile)}
          {layout.folders.map((section) => {
            const key = folderKey(section.folder.id);
            const item: NavItem = {
              key,
              kind: 'folder',
              id: section.folder.id,
              title: section.folder.name,
            };
            return (
              <div key={key} role="listitem" className="flex flex-col items-center gap-1">
                <FolderTile
                  section={section}
                  navKey={key}
                  dot={section.open ? null : dotOf(section.sessions)}
                  isStop={key === tabStop}
                  onToggle={() => folderCfg?.onToggleFold(section.folder.id)}
                  onFocus={() => setStop(key)}
                  onKeyDown={(e) => onNavKeyDown(e, item)}
                />
                {section.open && section.sessions.length > 0 && (
                  <div
                    data-folder-group={section.folder.id}
                    className="flex flex-col items-center gap-1 border-y border-[var(--surface-border)] py-1"
                  >
                    {section.sessions.map(railTile)}
                  </div>
                )}
              </div>
            );
          })}
          {shownDays.flatMap((g) => g.sessions).map(railTile)}
        </div>
      </nav>
    );
  }

  const row = (session: ListedSession) => {
    const item = sessionItem(session);
    return (
      <DragSource key={session.id} id={session.id}>
        {(liProps) => (
          <SessionRow
            liProps={liProps}
            session={session}
            navKey={item.key}
            selected={session.id === activeId}
            pinned={pins.includes(session.id)}
            canPin={canPin}
            detail={statusLine(session, layout.folderOf.get(session.id))}
            trailing={unreadDot(session)}
            isStop={item.key === tabStop}
            onOpen={() => onOpen(session.id)}
            onFocus={() => setStop(item.key)}
            onKeyDown={(e) => onNavKeyDown(e, item)}
            onRename={() => onRename(session.id, session.title)}
            onTogglePin={() => onTogglePin(session.id)}
            onDelete={() => onDelete(session.id, session.title)}
            onBackToRow={() => focusItem(item.key)}
            extraMenuItems={
              folderCfg ? (
                <>
                  <MenuItem
                    id="move-to-folder"
                    textValue={st('SESSIONS.MOVE_TO_FOLDER')}
                    isDisabled={!folderCfg.canEdit}
                    onAction={() => folderCfg.onMoveToFolder(session.id, session.title)}
                  >
                    <FolderInput className="h-4 w-4" aria-hidden="true" />
                    {st('SESSIONS.MOVE_TO_FOLDER')}
                  </MenuItem>
                  {filedIds.has(session.id) && (
                    <MenuItem
                      id="remove-from-folder"
                      textValue={st('SESSIONS.REMOVE_FROM_FOLDER')}
                      isDisabled={!folderCfg.canEdit}
                      onAction={() => folderCfg.onRemoveFromFolder(session.id)}
                    >
                      <FolderOutput className="h-4 w-4" aria-hidden="true" />
                      {st('SESSIONS.REMOVE_FROM_FOLDER')}
                    </MenuItem>
                  )}
                </>
              ) : undefined
            }
          />
        )}
      </DragSource>
    );
  };

  /**
   * A group of rows. A day group is a place to drop a conversation to take it out of its folder;
   * Pinned is not (a drag never pins or unpins).
   */
  const group = (g: SessionGroup<ListedSession>) => {
    const body = (zone?: ZoneProps) => (
      <section
        key={g.id}
        ref={zone?.ref}
        data-drop-over={zone?.['data-drop-over']}
        aria-label={st(GROUP_LABEL[g.id])}
        className={`mb-2 rounded-md ${DROP_MARK}`}
      >
        <h3 className="px-2 pb-1 pt-2 text-xs font-medium text-[var(--color-text-tertiary)]">
          {st(GROUP_LABEL[g.id])}
        </h3>
        <ul className="flex flex-col gap-0.5">{g.sessions.map(row)}</ul>
      </section>
    );
    if (g.id === 'pinned') return body();
    return (
      <DropZone key={g.id} id={dayDropId(g.id)}>
        {body}
      </DropZone>
    );
  };

  const folderSection = (section: (typeof layout.folders)[number]) => {
    const key = folderKey(section.folder.id);
    const item: NavItem = {
      key,
      kind: 'folder',
      id: section.folder.id,
      title: section.folder.name,
    };
    const controls = `${listId}-${section.folder.id}`;
    const at = shownFolders.findIndex((folder) => folder.id === section.folder.id);
    const header = (
      <FolderHeader
        section={section}
        navKey={key}
        dot={section.open ? null : dotOf(section.sessions)}
        controls={controls}
        isStop={key === tabStop}
        onToggle={() => folderCfg?.onToggleFold(section.folder.id)}
        onFocus={() => setStop(key)}
        onKeyDown={(e) => onNavKeyDown(e, item)}
        menu={
          folderCfg
            ? {
                canEdit: folderCfg.canEdit,
                canMoveUp: at > 0,
                canMoveDown: at >= 0 && at < shownFolders.length - 1,
                onNewConversation: () => folderCfg.onNewInFolder(section.folder.id),
                onRename: () => folderCfg.onRenameFolder(section.folder.id, section.folder.name),
                onShift: (step) => folderCfg.onShiftFolder(section.folder.id, step),
                onDelete: () => folderCfg.onDeleteFolder(section.folder.id, section.folder.name),
                onBackToHeader: () => focusItem(key),
              }
            : undefined
        }
      />
    );
    // A conversation dropped on the header, or anywhere on the folder (open or folded), goes in.
    return (
      <DropZone key={section.folder.id} id={folderDropId('body', section.folder.id)}>
        {(zone) => (
          <section
            ref={zone?.ref}
            data-drop-over={zone?.['data-drop-over']}
            aria-label={section.folder.name}
            className={`mb-1 rounded-md ${DROP_MARK}`}
          >
            <DropZone id={folderDropId('head', section.folder.id)}>
              {(headZone) => (
                <div
                  ref={headZone?.ref}
                  data-drop-over={headZone?.['data-drop-over']}
                  className={`rounded-md ${DROP_MARK}`}
                >
                  {header}
                </div>
              )}
            </DropZone>
            {section.open &&
              (section.sessions.length > 0 ? (
                <ul
                  id={controls}
                  className="ml-3.5 flex flex-col gap-0.5 border-l border-[var(--surface-border)] pl-1"
                >
                  {section.sessions.map(row)}
                </ul>
              ) : (
                <p
                  id={controls}
                  className="ml-3.5 px-2 py-1 pl-6 text-xs text-[var(--color-text-tertiary)]"
                >
                  {st(
                    section.pinnedCount > 0 ? 'SESSIONS.FOLDER_ALL_PINNED' : 'SESSIONS.FOLDER_EMPTY'
                  )}
                </p>
              ))}
          </section>
        )}
      </DropZone>
    );
  };

  const filedCount = shownFolders.reduce((sum, folder) => sum + folder.chats.length, 0);
  const limitMessage =
    shownFolders.length >= MAX_FOLDERS
      ? st('SESSIONS.FOLDERS_LIMIT_FOLDERS', { count: MAX_FOLDERS })
      : filedCount >= MAX_FILED
        ? st('SESSIONS.FOLDERS_LIMIT_FILED', { count: MAX_FILED })
        : null;

  const nothingListed = !items.some((item) => item.kind === 'session' || item.kind === 'folder');

  return (
    <nav aria-label={label} className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-1 px-3 pb-2 pt-3">
        <Button
          variant="ghost"
          size="sm"
          isIconOnly
          ref={widthButtonRef}
          onPress={onToggleWidth}
          aria-label={widthLabel}
          autoFocus={focusOnMount === 'header'}
        >
          {widthIcon}
        </Button>
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold text-[var(--color-text)]">
          {label}
        </h2>
        {newButton}
      </div>
      <div className="px-3 pb-2">
        <label htmlFor={searchId} className="sr-only">
          {st('SESSIONS.SEARCH_LABEL')}
        </label>
        <div className="flex items-center gap-2 rounded-lg border border-[var(--surface-border)] px-2 focus-within:ring-2 focus-within:ring-[var(--color-primary)]">
          <Search
            className="h-4 w-4 shrink-0 text-[var(--color-text-tertiary)]"
            aria-hidden="true"
          />
          <input
            id={searchId}
            ref={searchRef}
            type="search"
            value={query}
            autoFocus={focusOnMount === 'search'}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape' && query) {
                e.preventDefault();
                e.stopPropagation();
                setQuery('');
              } else if (e.key === 'ArrowDown') {
                e.preventDefault();
                focusItem(tabStop ?? undefined);
              }
            }}
            placeholder={st('SESSIONS.SEARCH_PLACEHOLDER')}
            className="h-8 min-w-0 flex-1 bg-transparent text-sm text-[var(--color-text)] outline-none placeholder:text-[var(--color-text-tertiary)]"
          />
        </div>
      </div>
      <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto px-2 pb-2 scrollbar-thin">
        {folderCfg?.unreadable && (
          <div
            role="alert"
            className="mx-1 mb-2 rounded-lg border border-status-error-text p-3 text-xs text-[var(--color-text)]"
          >
            <p className="font-medium">{st('SESSIONS.FOLDERS_UNREADABLE')}</p>
            <p className="mt-1 text-[var(--color-text-secondary)]">
              {st('SESSIONS.FOLDERS_UNREADABLE_TEXT')}
            </p>
            <Button
              variant="secondary"
              size="sm"
              className="mt-2"
              data-nav="startover"
              excludeFromTabOrder={tabStop !== 'startover'}
              onFocus={() => setStop('startover')}
              onKeyDown={(e) =>
                onNavKeyDown(e, { key: 'startover', kind: 'startover', id: '', title: '' })
              }
              onPress={folderCfg.onStartOver}
            >
              {st('SESSIONS.START_OVER')}
            </Button>
          </div>
        )}
        {nothingListed && (
          <p className="px-2 py-3 text-sm text-[var(--color-text-secondary)]">
            {st(searching ? 'SESSIONS.NO_MATCH' : 'SESSIONS.EMPTY')}
          </p>
        )}
        {shown.filter((g) => g.id === 'pinned').map(group)}
        {(layout.folders.length > 0 || showNewFolder) && (
          <section aria-label={st('SESSIONS.FOLDERS')} className="mb-2">
            <div
              className="px-2 pb-1 pt-2 text-xs font-medium text-[var(--color-text-tertiary)]"
              aria-hidden="true"
            >
              {st('SESSIONS.FOLDERS')}
            </div>
            {layout.folders.map(folderSection)}
            {limitMessage && (
              <p className="px-2 py-1 text-xs text-status-warning-text">{limitMessage}</p>
            )}
            {showNewFolder && folderCfg && (
              <AriaButton
                data-nav="new"
                aria-disabled={!folderCfg.canEdit || undefined}
                excludeFromTabOrder={tabStop !== 'new'}
                onPress={() => {
                  if (folderCfg.canEdit) folderCfg.onCreate();
                }}
                onFocus={() => setStop('new')}
                onKeyDown={(e) => onNavKeyDown(e, NEW_FOLDER_ITEM)}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm text-[var(--color-text-secondary)] outline-none transition-colors duration-150 hover:bg-[var(--surface-bg)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] aria-disabled:opacity-60 motion-reduce:transition-none"
              >
                <FolderPlus className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span className="truncate">{st('SESSIONS.NEW_FOLDER')}</span>
              </AriaButton>
            )}
          </section>
        )}
        {shownDays.map(group)}
        {folds && (
          <Button
            variant="ghost"
            size="sm"
            onPress={() => setShowOlder((v) => !v)}
            aria-expanded={showOlder}
            className="w-full justify-start gap-1 text-[var(--color-text-secondary)]"
          >
            {showOlder ? (
              <ChevronDown className="h-4 w-4" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-4 w-4" aria-hidden="true" />
            )}
            {st(showOlder ? 'SESSIONS.HIDE_OLDER' : 'SESSIONS.SHOW_OLDER', {
              count: olderCount,
            })}
          </Button>
        )}
      </div>
      <div className="flex min-h-10 shrink-0 items-center border-t border-[var(--surface-border)] px-3 text-xs text-[var(--color-text-secondary)]">
        {st('SESSIONS.COUNT', { count: sessions.length })}
      </div>
    </nav>
  );
}

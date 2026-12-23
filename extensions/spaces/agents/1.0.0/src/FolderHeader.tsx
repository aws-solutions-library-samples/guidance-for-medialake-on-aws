/**
 * A folder's header row: a button that folds and unfolds the folder (Enter, Space, a click).
 *
 * It is one item of the list's arrow-key order (`data-nav`), so folders add no Tab stop. It is
 * not a heading and not a session row (`data-session-row` is for conversations only). Its name
 * for a screen reader says what the folder holds: the count, the most urgent status of a folded
 * folder, and whether the open conversation is inside.
 */
import { Button as AriaButton } from 'react-aria-components';
import {
  ArrowDown,
  ArrowUp,
  ChevronRight,
  Folder,
  MoreHorizontal,
  Pencil,
  Plus,
  Trash2,
} from 'lucide-react';
import { Button, Menu, MenuItem, Tooltip } from '@/shared/components/ui/primitives';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import type { FolderSection } from './sessionFolders';

/** What a folded folder tells about the conversations inside it, most urgent first. */
export type FolderDot = 'needs-input' | 'failed' | 'running' | 'unread';

const DOT_CLASS: Record<FolderDot, string> = {
  'needs-input': 'bg-status-warning-text',
  failed: 'bg-status-error-text',
  running: 'bg-[var(--color-primary)] animate-pulse motion-reduce:animate-none',
  unread: 'bg-[var(--color-primary)]',
};

const DOT_LABEL: Record<FolderDot, string> = {
  'needs-input': 'STATUS.NEEDS_INPUT',
  failed: 'STATUS.FAILED',
  running: 'STATUS.RUNNING',
  unread: 'STATUS.UNREAD',
};

export interface FolderHeaderProps {
  section: FolderSection<{ id: string }>;
  navKey: string;
  /** Present when the folder is folded and something inside needs a look. */
  dot: FolderDot | null;
  /** The id of the list this header folds, for aria-controls. */
  controls: string;
  isStop: boolean;
  onToggle: () => void;
  onFocus: () => void;
  onKeyDown: (event: {
    key: string;
    preventDefault: () => void;
    continuePropagation: () => void;
  }) => void;
  /** The folder's "..." menu, drawn at the right edge; without it the header has none. */
  menu?: FolderMenuProps;
}

export interface FolderMenuProps {
  /** The folders were read: every change is offered. */
  canEdit: boolean;
  canMoveUp: boolean;
  canMoveDown: boolean;
  onNewConversation: () => void;
  onRename: () => void;
  onShift: (step: -1 | 1) => void;
  onDelete: () => void;
  /** Left on the menu button: back to the header. */
  onBackToHeader: () => void;
}

/** The folder's name for a screen reader: count, the urgent status when folded, the open mark. */
function useFolderName(section: FolderSection<{ id: string }>, dot: FolderDot | null): string {
  const st = useSpaceT();
  const { folder, open, count, containsActive } = section;
  const parts = [st('SESSIONS.FOLDER_NAME', { name: folder.name, count })];
  if (dot) parts.push(st(DOT_LABEL[dot]));
  if (containsActive && !open) parts.push(st('SESSIONS.FOLDER_HAS_OPEN'));
  return parts.join(', ');
}

export interface FolderTileProps {
  section: FolderSection<{ id: string }>;
  navKey: string;
  dot: FolderDot | null;
  isStop: boolean;
  onToggle: () => void;
  onFocus: () => void;
  onKeyDown: FolderHeaderProps['onKeyDown'];
}

/**
 * A folder in the narrow rail: one square tile with a folder glyph, the urgent dot of a folded
 * folder on its corner, and the name and count as its tooltip. A click folds or unfolds. The rail
 * has no menu and no drag; the full list (the drawer) has them.
 */
export function FolderTile({
  section,
  navKey,
  dot,
  isStop,
  onToggle,
  onFocus,
  onKeyDown,
}: FolderTileProps) {
  const name = useFolderName(section, dot);
  const { folder, open, count, containsActive } = section;
  return (
    <Tooltip content={`${folder.name} (${count})`} placement="right">
      <AriaButton
        data-nav={navKey}
        data-folder-tile={folder.id}
        data-has-open={containsActive && !open ? 'true' : undefined}
        aria-expanded={open}
        aria-label={name}
        excludeFromTabOrder={!isStop}
        onPress={onToggle}
        onFocus={onFocus}
        onKeyDown={onKeyDown}
        className={[
          'relative flex h-10 w-10 shrink-0 items-center justify-center rounded-lg outline-none',
          'text-[var(--color-text-secondary)] transition-colors duration-150 motion-reduce:transition-none',
          'hover:bg-[var(--surface-bg)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
          containsActive && !open ? 'bg-[var(--color-primary)]/15' : '',
        ].join(' ')}
      >
        <Folder className="h-5 w-5" aria-hidden="true" />
        {dot && (
          <span
            className={`absolute -right-0.5 -top-0.5 block h-2.5 w-2.5 rounded-full border border-[var(--surface-border)] ${DOT_CLASS[dot]}`}
            data-folder-dot={dot}
            aria-hidden="true"
          />
        )}
      </AriaButton>
    </Tooltip>
  );
}

export function FolderHeader({
  section,
  navKey,
  dot,
  controls,
  isStop,
  onToggle,
  onFocus,
  onKeyDown,
  menu,
}: FolderHeaderProps) {
  const st = useSpaceT();
  const { folder, open, count, containsActive } = section;
  const hasOpen = containsActive && !open;
  const actions = st('SESSIONS.FOLDER_ACTIONS_NAMED', { name: folder.name });
  const name = useFolderName(section, dot);
  return (
    <div className="group/row relative flex w-full items-center">
      <AriaButton
        data-nav={navKey}
        data-folder-header={folder.id}
        data-has-open={hasOpen ? 'true' : undefined}
        aria-expanded={open}
        aria-controls={open ? controls : undefined}
        aria-label={name}
        excludeFromTabOrder={!isStop}
        onPress={onToggle}
        onFocus={onFocus}
        onKeyDown={onKeyDown}
        className={[
          'flex w-full min-w-0 items-center gap-2 rounded-md py-1.5 pl-2 pr-9 text-left text-sm',
          'text-[var(--color-text)] outline-none transition-colors duration-150 motion-reduce:transition-none',
          'hover:bg-[var(--surface-bg)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
          hasOpen ? 'bg-[var(--color-primary)]/15' : '',
        ].join(' ')}
      >
        <ChevronRight
          className={`h-4 w-4 shrink-0 text-[var(--color-text-tertiary)] transition-transform duration-150 motion-reduce:transition-none ${open ? 'rotate-90' : ''}`}
          aria-hidden="true"
        />
        <Folder
          className="h-4 w-4 shrink-0 text-[var(--color-text-secondary)]"
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 truncate font-medium">{folder.name}</span>
        {dot && (
          <span
            className={`block h-2 w-2 shrink-0 rounded-full ${DOT_CLASS[dot]}`}
            data-folder-dot={dot}
            aria-hidden="true"
          />
        )}
        <span className="shrink-0 text-xs text-[var(--color-text-tertiary)]" aria-hidden="true">
          {count}
        </span>
      </AriaButton>
      {menu && (
        <div className="absolute right-1 top-1/2 -translate-y-1/2">
          <Menu
            placement="bottom end"
            aria-label={actions}
            menuChildren={
              <>
                <MenuItem
                  id="new-conversation"
                  textValue={st('SESSIONS.FOLDER_NEW_CONVERSATION')}
                  isDisabled={!menu.canEdit}
                  onAction={menu.onNewConversation}
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  {st('SESSIONS.FOLDER_NEW_CONVERSATION')}
                </MenuItem>
                <MenuItem
                  id="rename"
                  textValue={st('SESSIONS.FOLDER_RENAME')}
                  isDisabled={!menu.canEdit}
                  onAction={menu.onRename}
                >
                  <Pencil className="h-4 w-4" aria-hidden="true" />
                  {st('SESSIONS.FOLDER_RENAME')}
                </MenuItem>
                <MenuItem
                  id="up"
                  textValue={st('SESSIONS.FOLDER_MOVE_UP')}
                  isDisabled={!menu.canEdit || !menu.canMoveUp}
                  onAction={() => menu.onShift(-1)}
                >
                  <ArrowUp className="h-4 w-4" aria-hidden="true" />
                  {st('SESSIONS.FOLDER_MOVE_UP')}
                </MenuItem>
                <MenuItem
                  id="down"
                  textValue={st('SESSIONS.FOLDER_MOVE_DOWN')}
                  isDisabled={!menu.canEdit || !menu.canMoveDown}
                  onAction={() => menu.onShift(1)}
                >
                  <ArrowDown className="h-4 w-4" aria-hidden="true" />
                  {st('SESSIONS.FOLDER_MOVE_DOWN')}
                </MenuItem>
                <MenuItem
                  id="delete"
                  variant="danger"
                  textValue={st('SESSIONS.FOLDER_DELETE')}
                  isDisabled={!menu.canEdit}
                  onAction={menu.onDelete}
                >
                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                  {st('SESSIONS.FOLDER_DELETE')}
                </MenuItem>
              </>
            }
          >
            <Button
              variant="ghost"
              size="sm"
              isIconOnly
              excludeFromTabOrder
              data-folder-menu={folder.id}
              aria-label={actions}
              onKeyDown={(e) => {
                if (e.key === 'ArrowLeft') {
                  e.preventDefault();
                  menu.onBackToHeader();
                } else e.continuePropagation();
              }}
              className="h-7 min-h-7 w-7 min-w-7 opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 data-[pressed]:opacity-100 [@media(hover:none)]:opacity-100"
            >
              <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
            </Button>
          </Menu>
        </div>
      )}
    </div>
  );
}

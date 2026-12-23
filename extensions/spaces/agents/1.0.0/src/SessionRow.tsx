/**
 * One conversation row of the full list: the pressable row and its "..." menu.
 *
 * A component of its own so a wrapper (the drag source) can hold it, and so every row that is
 * listed more than once in code (Pinned, a folder, a day group) is the same row. It asks, it
 * does not decide: opening, renaming, pinning and deleting are the list's props.
 *
 * `liProps` goes on the `li`: the drag wrapper puts its ref and handlers there. The row itself
 * is a React Aria button, which keeps the press for itself; a wrapper that wants the mouse
 * down must listen in the capture phase (`onMouseDownCapture`).
 */
import type { HTMLAttributes, ReactNode } from 'react';
import { MoreHorizontal, Pencil, Pin, PinOff, Trash2 } from 'lucide-react';
import { Button, Menu, MenuItem, SessionListRow } from '@/shared/components/ui/primitives';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import type { SourceProps } from './FolderDrag';
import type { ListedSession } from './SessionList';

export interface SessionRowProps {
  session: ListedSession;
  /** The key this row has in the list's arrow-key order. */
  navKey: string;
  selected: boolean;
  pinned: boolean;
  canPin: boolean;
  detail: ReactNode;
  trailing: ReactNode;
  /** The one row (of the whole list) that is in the Tab order. */
  isStop: boolean;
  onOpen: () => void;
  onFocus: () => void;
  onKeyDown: (event: {
    key: string;
    preventDefault: () => void;
    continuePropagation: () => void;
  }) => void;
  onRename: () => void;
  onTogglePin: () => void;
  onDelete: () => void;
  /** Left on the menu button: back to the row. */
  onBackToRow: () => void;
  /** More menu items, put before Delete (the folder items). */
  extraMenuItems?: ReactNode;
  liProps?: SourceProps;
}

export function SessionRow({
  session,
  navKey,
  selected,
  pinned,
  canPin,
  detail,
  trailing,
  isStop,
  onOpen,
  onFocus,
  onKeyDown,
  onRename,
  onTogglePin,
  onDelete,
  onBackToRow,
  extraMenuItems,
  liProps,
}: SessionRowProps) {
  const st = useSpaceT();
  const actions = st('SESSIONS.ACTIONS_NAMED', { title: session.title });
  return (
    <li
      {...(liProps as HTMLAttributes<HTMLLIElement>)}
      className="group/row relative flex items-center gap-0.5 data-[dragging=true]:opacity-40 data-[draggable=true]:cursor-grab"
    >
      <SessionListRow
        title={session.title}
        selected={selected}
        onPress={onOpen}
        detail={detail}
        trailing={trailing}
        excludeFromTabOrder={!isStop}
        onFocus={onFocus}
        onKeyDown={onKeyDown}
        data-session-row={session.id}
        data-nav={navKey}
        className="pr-9"
      />
      <div className="absolute right-1 top-1/2 -translate-y-1/2">
        <Menu
          placement="bottom end"
          aria-label={actions}
          menuChildren={
            <>
              <MenuItem id="rename" textValue={st('SESSIONS.RENAME')} onAction={onRename}>
                <Pencil className="h-4 w-4" aria-hidden="true" />
                {st('SESSIONS.RENAME')}
              </MenuItem>
              <MenuItem
                id="pin"
                textValue={st(pinned ? 'SESSIONS.UNPIN' : 'SESSIONS.PIN')}
                isDisabled={!canPin}
                onAction={onTogglePin}
              >
                {pinned ? (
                  <PinOff className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <Pin className="h-4 w-4" aria-hidden="true" />
                )}
                {st(pinned ? 'SESSIONS.UNPIN' : 'SESSIONS.PIN')}
              </MenuItem>
              {extraMenuItems}
              <MenuItem
                id="delete"
                variant="danger"
                textValue={st('SESSIONS.DELETE_ACTION')}
                onAction={onDelete}
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
                {st('SESSIONS.DELETE_ACTION')}
              </MenuItem>
            </>
          }
        >
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            excludeFromTabOrder
            data-session-menu={session.id}
            aria-label={actions}
            onKeyDown={(e) => {
              if (e.key === 'ArrowLeft') {
                e.preventDefault();
                onBackToRow();
              } else e.continuePropagation();
            }}
            className="h-7 min-h-7 w-7 min-w-7 opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 data-[pressed]:opacity-100 [@media(hover:none)]:opacity-100"
          >
            <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
          </Button>
        </Menu>
      </div>
    </li>
  );
}

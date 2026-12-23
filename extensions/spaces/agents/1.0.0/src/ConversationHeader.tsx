/**
 * The title bar of the conversation panel: the burger that opens the sessions drawer (phones),
 * the title as the page's one h1, the status chip, a "..." menu (Rename, Delete) and the toggle
 * for the results panel.
 *
 * It only shows and asks. Whether the results panel is open, and renaming and deleting, are the
 * parent's. "Copy as markdown" is not here: it reads the thread, which this part does not touch.
 */
import type { Ref } from 'react';
import {
  Copy,
  MoreHorizontal,
  Pencil,
  PanelRight,
  PanelRightClose,
  Menu as BurgerIcon,
  Trash2,
} from 'lucide-react';
import { Button, Menu, MenuItem, Tooltip } from '@/shared/components/ui/primitives';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import type { SessionStatus } from './sessionStatus';

const CHIP_TONE: Record<SessionStatus, string> = {
  idle: 'text-[var(--color-text-secondary)]',
  running: 'text-[var(--color-primary)]',
  'needs-input': 'text-status-warning-text',
  failed: 'text-status-error-text',
};

const STATUS_LABEL: Record<SessionStatus, string> = {
  idle: 'STATUS.IDLE',
  running: 'STATUS.RUNNING',
  'needs-input': 'STATUS.NEEDS_INPUT',
  failed: 'STATUS.FAILED',
};

interface Props {
  title: string;
  /** Null on the start screen: no chip and no menu, there is no session yet. */
  status: SessionStatus | null;
  /** Phones: the burger that opens the sessions drawer (set with `burgerRef`). */
  onBurger?: () => void;
  burgerRef?: Ref<HTMLButtonElement>;
  onRename?: () => void;
  onDelete?: () => void;
  /** Copies the conversation as Markdown; absent where the thread cannot be read. */
  onCopyMarkdown?: () => void;
  /** The session can show its panel (Activity and Generated are always in it). */
  resultsAvailable: boolean;
  resultsOpen: boolean;
  /** A tab appeared while the panel was shut (narrow windows do not open on their own). */
  resultsHasNew: boolean;
  onToggleResults: () => void;
  toggleRef: Ref<HTMLButtonElement>;
}

export function ConversationHeader({
  title,
  status,
  onBurger,
  burgerRef,
  onRename,
  onDelete,
  onCopyMarkdown,
  resultsAvailable,
  resultsOpen,
  resultsHasNew,
  onToggleResults,
  toggleRef,
}: Props) {
  const st = useSpaceT();
  const toggleLabel = st(resultsOpen ? 'PANEL.HIDE_RESULTS' : 'PANEL.SHOW_RESULTS');
  return (
    <header className="flex h-12 shrink-0 items-center gap-2 border-b border-[var(--surface-border)] px-3">
      {onBurger && (
        <Button
          variant="ghost"
          size="sm"
          isIconOnly
          ref={burgerRef}
          onPress={onBurger}
          aria-label={st('SESSIONS.OPEN_LIST')}
        >
          <BurgerIcon className="h-4 w-4" aria-hidden="true" />
        </Button>
      )}
      <h1 className="min-w-0 truncate text-sm font-semibold text-[var(--color-text)]">{title}</h1>
      {status && (
        <span
          data-testid="status-chip"
          data-chip-status={status}
          className={`shrink-0 rounded-full border border-[var(--surface-border)] px-2 py-0.5 text-xs ${CHIP_TONE[status]}`}
        >
          {st(STATUS_LABEL[status])}
        </span>
      )}
      <div className="ml-auto flex shrink-0 items-center gap-1">
        {status && onRename && onDelete && (
          <Menu
            placement="bottom end"
            aria-label={st('SESSIONS.MORE')}
            menuChildren={
              <>
                <MenuItem id="rename" textValue={st('SESSIONS.RENAME')} onAction={onRename}>
                  <Pencil className="h-4 w-4" aria-hidden="true" />
                  {st('SESSIONS.RENAME')}
                </MenuItem>
                {onCopyMarkdown && (
                  <MenuItem id="copy" textValue={st('COPY.ACTION')} onAction={onCopyMarkdown}>
                    <Copy className="h-4 w-4" aria-hidden="true" />
                    {st('COPY.ACTION')}
                  </MenuItem>
                )}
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
            <Button variant="ghost" size="sm" isIconOnly aria-label={st('SESSIONS.MORE')}>
              <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
            </Button>
          </Menu>
        )}
        <Tooltip content={toggleLabel} placement="bottom">
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            ref={toggleRef}
            onPress={onToggleResults}
            isDisabled={!resultsAvailable}
            aria-label={toggleLabel}
            aria-expanded={resultsOpen}
            aria-keyshortcuts="Control+. Meta+."
            data-new={resultsHasNew && !resultsOpen ? '' : undefined}
            className="relative"
          >
            {resultsOpen ? (
              <PanelRightClose className="h-4 w-4" aria-hidden="true" />
            ) : (
              <PanelRight className="h-4 w-4" aria-hidden="true" />
            )}
            {resultsHasNew && !resultsOpen && (
              <span
                className="absolute right-1 top-1 h-2 w-2 rounded-full bg-[var(--color-primary)]"
                aria-hidden="true"
              />
            )}
          </Button>
        </Tooltip>
      </div>
    </header>
  );
}

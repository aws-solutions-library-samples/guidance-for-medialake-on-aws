/**
 * The "Move to folder" box: No folder, each folder, and "New folder...". One choice files the
 * conversation (or takes it out) and closes the box. Arrow keys move between the choices, Enter
 * and Space choose, Esc closes. It is the keyboard and phone path for filing; the mouse can also
 * drag a row onto a folder.
 */
import { useEffect, useRef } from 'react';
import { Check, Folder, FolderOutput, Plus } from 'lucide-react';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import type { Folder as FolderItem } from './sessionFolders';

export interface FolderPickerProps {
  /** The conversation's title, shown under the heading. */
  title: string;
  folders: readonly FolderItem[];
  /** The folder the conversation is in now, or null. */
  currentId: string | null;
  /** A folder id, or null for "No folder". */
  onPick: (folderId: string | null) => void;
  onNewFolder: () => void;
  onClose: () => void;
}

export function FolderPicker({
  title,
  folders,
  currentId,
  onPick,
  onNewFolder,
  onClose,
}: FolderPickerProps) {
  const st = useSpaceT();
  const group = useRef<HTMLDivElement>(null);
  const options = [
    {
      key: '',
      label: st('SESSIONS.PICKER_NO_FOLDER'),
      icon: FolderOutput,
      checked: currentId === null,
    },
    ...folders.map((folder) => ({
      key: folder.id,
      label: folder.name,
      icon: Folder,
      checked: folder.id === currentId,
    })),
  ];

  // The choice in force has the focus, else the first.
  useEffect(() => {
    const buttons = group.current?.querySelectorAll<HTMLElement>('[role="radio"]');
    const checked = group.current?.querySelector<HTMLElement>('[aria-checked="true"]');
    (checked ?? buttons?.[0])?.focus();
  }, []);

  const onKeyDown = (event: React.KeyboardEvent) => {
    const buttons = [...(group.current?.querySelectorAll<HTMLElement>('[role="radio"]') ?? [])];
    const at = buttons.indexOf(document.activeElement as HTMLElement);
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      buttons[Math.min(at + 1, buttons.length - 1)]?.focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      buttons[Math.max(at - 1, 0)]?.focus();
    }
  };

  const choice =
    'flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm text-[var(--color-text)] outline-none hover:bg-[var(--surface-bg)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]';
  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={st('SESSIONS.PICKER_TITLE')}>
      <div className="space-y-3">
        <div>
          <p className="text-sm font-semibold text-[var(--color-text)]">
            {st('SESSIONS.PICKER_TITLE')}
          </p>
          <p className="truncate text-xs text-[var(--color-text-secondary)]">{title}</p>
        </div>
        <div
          ref={group}
          role="radiogroup"
          aria-label={st('SESSIONS.FOLDERS')}
          onKeyDown={onKeyDown}
          className="flex max-h-64 flex-col gap-0.5 overflow-y-auto"
        >
          {options.map(({ key, label, icon: Icon, checked }) => (
            <button
              key={key || 'none'}
              type="button"
              role="radio"
              aria-checked={checked}
              tabIndex={-1}
              className={`${choice} ${checked ? 'bg-[var(--color-primary)]/15' : ''}`}
              onClick={() => onPick(key || null)}
            >
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate">{label}</span>
              {checked && <Check className="h-4 w-4 shrink-0" aria-hidden="true" />}
            </button>
          ))}
          <button
            type="button"
            role="radio"
            aria-checked={false}
            tabIndex={-1}
            className={choice}
            onClick={onNewFolder}
          >
            <Plus className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate">{st('SESSIONS.NEW_FOLDER_DOTS')}</span>
          </button>
        </div>
        <div className="flex justify-end">
          <Button variant="secondary" size="sm" onPress={onClose}>
            {st('SESSIONS.CANCEL')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

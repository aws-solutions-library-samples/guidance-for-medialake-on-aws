/**
 * The small boxes of folders: a name box (new folder, rename) and a confirm box (delete a folder,
 * start over). The parent decides what a press does; these only ask and check the name.
 *
 * The name is checked here with the same rules the stored change uses (`validate`), so a bad name
 * shows a line under the box and the box stays open; a good one closes the box at once and the
 * change shows in the list at once.
 */
import { useState } from 'react';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useSpaceT } from '@/features/spaces/useSpaceT';
import type { FolderError } from './sessionFolders';

const NAME_FIELD_MAX = 80;

const NAME_ERROR: Partial<Record<FolderError, string>> = {
  'name-empty': 'SESSIONS.FOLDER_NAME_EMPTY',
  'name-long': 'SESSIONS.FOLDER_NAME_LONG',
  'name-duplicate': 'SESSIONS.FOLDER_NAME_TAKEN',
};

export interface FolderNameDialogProps {
  /** The box's accessible name and heading. */
  title: string;
  /** The label of the button that saves. */
  action: string;
  initial?: string;
  /** The problem with this name, or null when it is fine (no write happens here). */
  validate: (name: string) => FolderError | null;
  onSubmit: (name: string) => void;
  onClose: () => void;
}

/** Shown while a folder is made or renamed; mount it only while open. */
export function FolderNameDialog({
  title,
  action,
  initial = '',
  validate,
  onSubmit,
  onClose,
}: FolderNameDialogProps) {
  const st = useSpaceT();
  const [value, setValue] = useState(initial);
  const [problem, setProblem] = useState<FolderError | null>(null);
  const message = problem ? NAME_ERROR[problem] : undefined;
  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={title}>
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          const error = validate(value);
          if (error) setProblem(error);
          else onSubmit(value);
        }}
      >
        <label className="block space-y-1.5 text-sm font-semibold text-[var(--color-text)]">
          {st('SESSIONS.FOLDER_NAME_LABEL')}
          <input
            autoFocus
            value={value}
            maxLength={NAME_FIELD_MAX}
            aria-invalid={message ? true : undefined}
            onChange={(e) => {
              setValue(e.target.value);
              setProblem(null);
            }}
            onFocus={(e) => e.currentTarget.select()}
            className="block h-9 w-full rounded-lg border border-[var(--surface-border)] bg-transparent px-3 text-sm font-normal text-[var(--color-text)] outline-none focus:ring-2 focus:ring-[var(--color-primary)]"
          />
        </label>
        <p role="alert" className="min-h-4 text-xs text-status-error-text">
          {message ? st(message) : ''}
        </p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" size="sm" onPress={onClose}>
            {st('SESSIONS.CANCEL')}
          </Button>
          <Button type="submit" variant="primary" size="sm">
            {action}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

export interface FolderConfirmDialogProps {
  title: string;
  text: string;
  action: string;
  /** A red button, for what removes something. */
  danger?: boolean;
  onConfirm: () => void;
  onClose: () => void;
}

/** Shown while a question waits; mount it only while open. The Cancel button has the focus. */
export function FolderConfirmDialog({
  title,
  text,
  action,
  danger = false,
  onConfirm,
  onClose,
}: FolderConfirmDialogProps) {
  const st = useSpaceT();
  return (
    <Dialog isOpen onClose={onClose} size="sm" aria-label={title}>
      <div className="space-y-4">
        <p className="text-sm font-semibold text-[var(--color-text)]">{title}</p>
        <p className="text-sm text-[var(--color-text-secondary)]">{text}</p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" size="sm" autoFocus onPress={onClose}>
            {st('SESSIONS.CANCEL')}
          </Button>
          <Button variant={danger ? 'danger' : 'primary'} size="sm" onPress={onConfirm}>
            {action}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

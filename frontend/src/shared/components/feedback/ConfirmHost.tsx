/**
 * ConfirmHost — renders the active confirm()/prompt() dialog.
 *
 * Mount once at the app root (next to `<Toaster />`). Subscribes to the
 * confirm store and renders a themed, accessible RAC `Dialog` for the current
 * request. Provides i18n'd default button labels; callers may override copy.
 */

import { useState, type KeyboardEvent } from 'react';
import { AlertTriangle } from 'lucide-react';
import { Button, Dialog, Input } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useConfirmCurrent, useConfirmActions } from './confirmStore';

export function ConfirmHost() {
  const { t } = useI18n(['common']);
  const current = useConfirmCurrent();
  const { resolveCurrent } = useConfirmActions();
  const [value, setValue] = useState('');
  const [seededId, setSeededId] = useState<number | null>(null);

  const isPrompt = current?.kind === 'prompt';

  // Seed the input with the prompt's default value when a new request opens.
  // Adjusting state during render (rather than in an effect) is the
  // React-recommended pattern for resetting state on prop change.
  if (current && current.id !== seededId) {
    setSeededId(current.id);
    setValue(current.kind === 'prompt' ? current.defaultValue : '');
  }

  if (!current) return null;

  const isDanger = current.tone === 'danger';
  const title = current.title ?? t('CONFIRMATION.DEFAULT_TITLE');
  const message = current.message;
  // The dialog is named by its title, so a screen reader announces the question. A title that
  // is not plain text falls back to the default title.
  const dialogName = typeof title === 'string' ? title : t('CONFIRMATION.DEFAULT_TITLE');
  const confirmLabel = current.confirmLabel ?? t('ACTIONS.CONFIRM');
  const cancelLabel = current.cancelLabel ?? t('ACTIONS.CANCEL');

  const handleCancel = () => resolveCurrent(isPrompt ? null : false);
  const handleConfirm = () => resolveCurrent(isPrompt ? value : true);

  const handleInputKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      handleConfirm();
    }
  };

  return (
    <Dialog isOpen onClose={handleCancel} size="sm" aria-label={dialogName}>
      <div className="flex flex-col gap-4">
        <header className="flex items-center gap-2">
          {isDanger && (
            <span
              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-status-error-bg text-status-error-text"
              aria-hidden="true"
            >
              <AlertTriangle size={20} />
            </span>
          )}
          <h2 className="text-lg font-semibold text-text">{title}</h2>
        </header>

        {message && <p className="text-sm text-text-secondary">{message}</p>}

        {isPrompt && (
          <Input
            aria-label={typeof title === 'string' ? title : t('CONFIRMATION.DEFAULT_TITLE')}
            value={value}
            onChange={setValue}
            placeholder={current.placeholder}
            onKeyDown={handleInputKeyDown}
            autoFocus
          />
        )}

        <footer className="flex justify-end gap-2">
          <Button variant="ghost" onPress={handleCancel}>
            {cancelLabel}
          </Button>
          <Button variant={isDanger ? 'danger' : 'primary'} onPress={handleConfirm}>
            {confirmLabel}
          </Button>
        </footer>
      </div>
    </Dialog>
  );
}

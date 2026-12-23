/**
 * The frame of the results panel: a header (title and a close button, an arrow back on a phone)
 * over the results body (`ResultsArea`). The same frame is the `aside` of a wide window and the
 * body of the sheet in a narrower one.
 */
import type { ReactNode, Ref } from 'react';
import { ArrowLeft, X } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useSpaceT } from '@/features/spaces/useSpaceT';

export function ResultsPanelFrame({
  onClose,
  back,
  closeRef,
  children,
}: {
  onClose: () => void;
  /** Phones: an arrow back to the chat instead of an X. */
  back?: boolean;
  closeRef?: Ref<HTMLButtonElement>;
  children: ReactNode;
}) {
  const st = useSpaceT();
  return (
    <>
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-[var(--surface-border)] px-3">
        {back && (
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            ref={closeRef}
            onPress={onClose}
            aria-label={st('PANEL.BACK')}
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          </Button>
        )}
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold text-[var(--color-text)]">
          {st('RESULTS.LABEL')}
        </h2>
        {!back && (
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            ref={closeRef}
            onPress={onClose}
            aria-label={st('PANEL.CLOSE_RESULTS')}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </Button>
        )}
      </div>
      {children}
    </>
  );
}

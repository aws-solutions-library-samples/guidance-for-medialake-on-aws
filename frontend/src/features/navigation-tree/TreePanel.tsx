import { useState } from 'react';
import { PanelLeftClose, PanelLeftOpen, Plus } from 'lucide-react';
import { PermissionGate } from '@/authorization';
import { Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { CollectionTree } from '@/features/collections/tree';

export interface TreePanelProps {
  selectedId?: string | null;
  onSelect: (collectionId: string) => void;
  /** Opens the create dialog owned by the page, so the panel holds no dialog state. */
  onCreate?: () => void;
  className?: string;
}

/**
 * The collections hierarchy, filling the height of the row it sits in.
 *
 * No sticky offset, no fixed positioning, no scroll listeners, no measured geometry. All of
 * that existed to keep the panel in view while the PAGE scrolled, and the page no longer
 * scrolls: the collections page is a fixed shell whose only scrolling region is the grid
 * beside this panel (see `collections/index.tsx`). A panel inside a shell that does not move
 * cannot scroll away, so `h-full` is the whole implementation.
 *
 * Two things the previous versions got wrong are worth keeping in mind before adding any of
 * that machinery back:
 *
 * - `sticky` does not work under `<main>`. Main carries `overflow-y-auto`, which makes it
 *   the containing scrollport for a sticky descendant, but it has no definite height — it
 *   grows to fit content and never scrolls, so the document scrolls instead and a sticky
 *   descendant simply travels away with it.
 * - measured positioning made the panel visibly JUMP shortly after load, because the
 *   thing being measured moves as the page settles (the count label appears, covers load,
 *   the grid re-chunks). Deriving position from layout that is still changing means
 *   rendering the intermediate states.
 */
export function TreePanel({ selectedId, onSelect, onCreate, className }: TreePanelProps) {
  const { t } = useI18n(['collections', 'common']);
  const [isOpen, setOpen] = useState(true);

  if (!isOpen) {
    return (
      <div className={`hidden shrink-0 md:block ${className ?? ''}`}>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setOpen(true)}
          aria-label={t('TREE.SHOW')}
          data-testid="tree-expand-panel"
        >
          <PanelLeftOpen className="h-4 w-4" />
        </Button>
      </div>
    );
  }

  return (
    <aside
      className={
        'hidden h-full w-60 shrink-0 flex-col overflow-hidden md:flex ' +
        surfaceClasses('panel', { rounded: 'lg' }) +
        (className ? ` ${className}` : '')
      }
      aria-label={t('TREE.TITLE')}
      data-testid="collections-tree-panel"
    >
      <div className="flex shrink-0 items-center gap-1 border-b border-[var(--panel-border)] px-2 py-1.5">
        <h2 className="flex-1 truncate text-xs font-semibold uppercase tracking-wide text-text-secondary">
          {t('TREE.TITLE')}
        </h2>
        {onCreate && (
          <PermissionGate action="create" subject="Collection">
            <Button
              variant="ghost"
              size="sm"
              onPress={onCreate}
              aria-label={t('ACTIONS.CREATE')}
              className="!h-6 !w-6 !min-w-6 !p-0"
              data-testid="tree-create-root"
            >
              <Plus className="h-4 w-4" />
            </Button>
          </PermissionGate>
        )}
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setOpen(false)}
          aria-label={t('TREE.HIDE')}
          className="!h-6 !w-6 !min-w-6 !p-0"
          data-testid="tree-collapse-panel"
        >
          <PanelLeftClose className="h-4 w-4" />
        </Button>
      </div>

      {/* min-h-0 is load-bearing: without it a flex child refuses to shrink below its
          content height, so the panel grows past its own bounds instead of being scrolled.
          No `overflow-y-auto` here on purpose — the tree virtualizes over this height and
          owns the single scroll region. Adding one back gives a scrollbar inside a
          scrollbar. */}
      <div className="min-h-0 flex-1 px-1 py-1">
        <CollectionTree selectedId={selectedId} onSelect={onSelect} fillHeight />
      </div>
    </aside>
  );
}

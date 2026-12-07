/**
 * TreeNodeRow — one rendered row.
 *
 * Ownership split, per the architecture decision:
 *
 * * **Arborist owns tree semantics** — the row's `role`, keyboard navigation,
 *   selection, expansion and drag. This component must not add competing tree
 *   roles or key handlers, or assistive tech sees two trees.
 * * **React Aria owns the controls inside the row** — the actions menu, the rename
 *   field. Those are ordinary widgets that happen to live in a row.
 *
 * The expander and the actions button are excluded from the tab order: tree rows are
 * reached with arrow keys, and making every row contribute two extra tab stops would
 * make Tab useless for leaving the tree.
 *
 * ## Visual decisions
 *
 * Every one of these replaces something that read badly on screen:
 *
 * * **No generic folder icon.** Every row had an identical folder glyph, so a column
 *   of them conveyed nothing while adding the most visual noise on the panel. In its
 *   place, one 14px chip: the collection's accent colour when it has one, a quiet
 *   folder outline when it does not. Same footprint either way, so names stay
 *   aligned — but now the marker identifies the row instead of decorating it, and it
 *   matches the accent shown on the card.
 * * **Indent guides.** 16px of indentation alone made a three-level tree read as a
 *   flat list. Thin vertical rules at each ancestor level make depth legible at a
 *   glance, which is the whole reason a tree exists.
 * * **Actions overlay instead of reserving width.** Reserving 28px for a
 *   hover-only button costs 11% of a 256px panel on every row, permanently, and it
 *   was truncating names to pay for it. The button now sits over the row's right
 *   edge on hover, against the row background.
 * * **A selected row is unmistakable** — accent bar, tinted background and a heavier
 *   label, rather than the barely-perceptible tint it had.
 */

import { useState, type CSSProperties } from 'react';
import type { NodeRendererProps } from 'react-arborist';
import { ChevronRight, Folder, Loader2, MoreHorizontal, Share2, Sparkles } from 'lucide-react';
import { clsx } from 'clsx';
import { Button, Input, Menu, MenuItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useTreeStore } from './tree-store';
import { TREE_INDENT, type TreeProjectionNode } from './tree-model';

export interface TreeNodeRowCallbacks {
  onRename: (id: string, name: string) => void;
  onCreateChild: (parentId: string) => void;
  onDelete: (id: string) => void;
  onLoadMore: (parentId: string) => void;
  onActivate: (id: string) => void;
}

/**
 * Row style with the width pinned to the container.
 *
 * Paired with the `min-w-0` override on Arborist's row container in
 * {@link NavigationTree} — see the note there for why an indented row was wider than
 * the panel. This half makes the row itself fill exactly the container so the flex
 * label has a definite width to shrink against.
 */
function containedStyle(style: CSSProperties): CSSProperties {
  return { ...style, width: '100%' };
}

/** Vertical rules marking each ancestor level, so depth is readable. */
function IndentGuides({ level }: { level: number }) {
  if (level === 0) return null;
  return (
    <>
      {Array.from({ length: level }, (_, i) => (
        <span
          key={i}
          aria-hidden="true"
          className="pointer-events-none absolute top-0 h-full border-l border-[var(--surface-border)]"
          // Half an indent in, so the rule sits between the parent's marker and its
          // children rather than colliding with either.
          style={{ left: i * TREE_INDENT + TREE_INDENT / 2 + 2 }}
        />
      ))}
    </>
  );
}

export function TreeNodeRow({
  node,
  style,
  dragHandle,
  callbacks,
}: NodeRendererProps<TreeProjectionNode> & { callbacks: TreeNodeRowCallbacks }) {
  const { t } = useI18n(['collections', 'common']);
  const [isRenaming, setIsRenaming] = useState(false);
  const [draft, setDraft] = useState('');
  const isPending = useTreeStore((s) => s.pending.has(node.id));

  const data = node.data;

  // The synthetic paging row: a button, not a tree item with contents.
  if (data.isLoadMore) {
    return (
      <div style={containedStyle(style)} className="relative flex items-center">
        <IndentGuides level={node.level} />
        <button
          type="button"
          tabIndex={-1}
          onClick={() => callbacks.onLoadMore(data.parentId as string)}
          className="ml-6 rounded px-1.5 py-0.5 text-xs text-[var(--color-primary)] hover:underline"
          data-testid="tree-load-more"
        >
          {t('TREE.LOAD_MORE')}
        </button>
      </div>
    );
  }

  const entity = data.entity;
  if (!entity) return null;

  const canExpand = !entity.childrenLoaded || entity.childIds.length > 0 || entity.hasMoreChildren;

  const commitRename = () => {
    setIsRenaming(false);
    callbacks.onRename(entity.id, draft);
  };

  return (
    <div
      style={containedStyle(style)}
      ref={dragHandle}
      className={clsx(
        'group relative flex h-full items-center gap-1.5 rounded-md pr-1.5 text-sm',
        'transition-colors duration-100',
        node.isSelected
          ? 'bg-[var(--color-primary-subtle)] font-medium text-[var(--color-primary-text)]'
          : 'text-text hover:bg-[var(--surface-bg-hover)]',
        // A move awaiting confirmation stays in place but reads as provisional.
        isPending && 'opacity-60'
      )}
      data-testid="tree-row"
      data-node-id={entity.id}
    >
      <IndentGuides level={node.level} />

      {/* Selection is announced by a bar at the row's edge, not by colour alone. */}
      {node.isSelected && (
        <span
          aria-hidden="true"
          className="absolute left-0 top-1 h-[calc(100%-0.5rem)] w-0.5 rounded-full bg-[var(--color-primary)]"
        />
      )}

      {/* Expander — a fixed-width slot whether or not it holds a chevron, so every
          label on a level starts at the same x. */}
      {canExpand ? (
        <button
          type="button"
          tabIndex={-1}
          aria-label={
            node.isOpen
              ? t('TREE.COLLAPSE', { name: entity.name })
              : t('TREE.EXPAND', { name: entity.name })
          }
          onClick={(e) => {
            e.stopPropagation();
            node.toggle();
          }}
          className="flex h-5 w-4 shrink-0 items-center justify-center rounded text-text-secondary hover:text-text"
          data-testid="tree-expander"
        >
          {entity.childrenLoading ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <ChevronRight
              className={clsx(
                'h-3.5 w-3.5 transition-transform duration-150',
                node.isOpen && 'rotate-90'
              )}
            />
          )}
        </button>
      ) : (
        <span className="h-5 w-4 shrink-0" aria-hidden="true" />
      )}

      {/* Identity marker: accent colour when set, quiet folder outline otherwise. */}
      <span className="flex h-4 w-4 shrink-0 items-center justify-center" aria-hidden="true">
        {entity.color ? (
          <span
            className="h-2.5 w-2.5 rounded-sm ring-1 ring-inset ring-[var(--surface-border)]"
            style={{ backgroundColor: entity.color }}
          />
        ) : (
          <Folder className="h-3.5 w-3.5 text-text-secondary/60" />
        )}
      </span>

      {isRenaming ? (
        <Input
          aria-label={t('TREE.RENAME_LABEL', { name: entity.name })}
          value={draft}
          onChange={setDraft}
          autoFocus
          onKeyDown={(e) => {
            if (e.key === 'Enter') commitRename();
            // Escape must not bubble: Arborist would also treat it as "clear
            // selection", so a cancelled rename would deselect the row too.
            if (e.key === 'Escape') {
              e.stopPropagation();
              setIsRenaming(false);
            }
          }}
          className="flex-1 [&_input]:h-6 [&_input]:py-0 [&_input]:text-sm"
          data-testid="tree-rename-input"
        />
      ) : (
        <button
          type="button"
          tabIndex={-1}
          onDoubleClick={() => {
            if (!entity.permissions.canRename) return;
            setDraft(entity.name);
            setIsRenaming(true);
          }}
          onClick={() => callbacks.onActivate(entity.id)}
          className="min-w-0 flex-1 truncate text-left"
          title={entity.name}
          data-testid="tree-row-label"
        >
          {entity.name}
        </button>
      )}

      {/* State markers, and the count. Faded under the actions overlay on hover so
          the two never appear stacked on top of each other. */}
      {!isRenaming && (
        <span className="flex shrink-0 items-center gap-1 text-text-secondary transition-opacity group-hover:opacity-0">
          {entity.isSmart && (
            <span title={t('CARD.SMART_COLLECTION')} data-testid="tree-smart-marker">
              <Sparkles className="h-3 w-3" aria-hidden="true" />
            </span>
          )}
          {entity.isShared && (
            <span title={t('CARD.SHARE_SCOPE.SHARED')} data-testid="tree-shared-marker">
              <Share2 className="h-3 w-3" aria-hidden="true" />
            </span>
          )}
          {entity.assetCount > 0 && (
            <span
              className="text-xs tabular-nums"
              title={t('COUNTS.ASSETS', { count: entity.assetCount })}
            >
              {entity.assetCount}
            </span>
          )}
        </span>
      )}

      {/* Row actions — React Aria owns this menu. Overlaid rather than inline: see
          the module note on why reserving the width was worse. */}
      {!isRenaming && (
        <div className="absolute right-0.5 opacity-0 focus-within:opacity-100 group-hover:opacity-100">
          <Menu
            aria-label={t('TREE.ACTIONS_LABEL', { name: entity.name })}
            placement="bottom end"
            onAction={(key) => {
              if (key === 'rename') {
                setDraft(entity.name);
                setIsRenaming(true);
              } else if (key === 'new') {
                callbacks.onCreateChild(entity.id);
              } else if (key === 'delete') {
                callbacks.onDelete(entity.id);
              }
            }}
            menuChildren={
              <>
                <MenuItem id="rename" isDisabled={!entity.permissions.canRename}>
                  {t('common:ACTIONS.RENAME')}
                </MenuItem>
                <MenuItem id="new" isDisabled={!entity.permissions.canCreateChildren}>
                  {t('DETAIL.NEW_SUBCOLLECTION')}
                </MenuItem>
                <MenuItem id="delete" variant="danger" isDisabled={!entity.permissions.canMove}>
                  {t('common:ACTIONS.DELETE')}
                </MenuItem>
              </>
            }
          >
            <Button
              variant="ghost"
              size="sm"
              excludeFromTabOrder
              aria-label={t('TREE.ACTIONS_LABEL', { name: entity.name })}
              className="!h-6 !w-6 !min-w-6 !p-0"
              data-testid="tree-row-actions"
            >
              <MoreHorizontal className="h-4 w-4" />
            </Button>
          </Menu>
        </div>
      )}
    </div>
  );
}

/**
 * NavigationTree — the Arborist composition root.
 *
 * This is the ONLY module that imports `react-arborist`. Everything else works in
 * domain terms, which is what keeps a renderer swap a contained change and lets
 * the move rules be tested without mounting a tree.
 *
 * Row height is fixed. Variable heights are the main cause of virtualization
 * jank, and the spec calls for a density mode rather than per-row measurement if
 * richer rows are ever needed.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Tree } from 'react-arborist';
import { clsx } from 'clsx';
import type { TreeApi } from 'react-arborist';
import { Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import {
  domainParentId,
  isLoadMoreId,
  isSyntheticId,
  countVisibleRows,
  projectTree,
  TREE_INDENT,
  TREE_ROW_HEIGHT,
  type TreeProjectionNode,
} from './tree-model';
import { planFromDrop, type MovePlan } from './tree-dnd-policy';
import { useTreeCommands } from './tree-commands';
import { useLoadChildren, useTreeRoots } from './tree-selectors';
import { useTreeStore, type NodeId } from './tree-store';
import { TreeNodeRow, type TreeNodeRowCallbacks } from './TreeNodeRow';

/**
 * Row geometry comes from the shared metrics so the row renderer's indent GUIDES
 * line up with the indentation Arborist applies. Two sources would drift.
 */

export interface NavigationTreeHandlers {
  /** A legal drop was made. The handler confirms and then moves. */
  onMoveRequest: (plan: MovePlan) => void;
  /** Move chosen from a row menu: the handler picks the destination. */
  onMoveMenu: (id: string) => void;
  onDelete: (id: string) => void;
  onRecover: (id: string) => void;
}

export interface NavigationTreeProps {
  /** Highlighted node, e.g. the collection currently open. */
  selectedId?: string | null;
  /** Called when a row is activated (click or Enter). */
  onSelect?: (id: string) => void;
  /**
   * What the row actions and a drop do beyond the tree itself. The collections tree
   * (`features/collections/tree`) supplies the move confirmation and the dialogs; without
   * handlers a drop moves at once and the menu actions that need a dialog do nothing.
   */
  handlers?: NavigationTreeHandlers;
  /** Explicit height in px. Omit to size to the row count. */
  height?: number;
  /**
   * Fill the parent's height instead of sizing to the row count.
   *
   * For a fixed-height panel this is what keeps ONE scroll region. Sizing to content
   * inside a scrollable panel gives two: the panel's, and Arborist's once the rows
   * outgrow the cap — a scrollbar inside a scrollbar, where the wheel moves whichever
   * the pointer happens to be over.
   */
  fillHeight?: boolean;
  width?: number | string;
  className?: string;
}

export function NavigationTree({
  selectedId = null,
  onSelect,
  handlers,
  height,
  fillHeight = false,
  width = '100%',
  className,
}: NavigationTreeProps) {
  const { t } = useI18n(['collections', 'common']);
  const treeRef = useRef<TreeApi<TreeProjectionNode> | null>(null);

  // Arborist requires an explicit pixel height, and deriving it is subtler than it
  // looks. Measuring the container is circular here: the panel's height comes from
  // its content, the content is the tree, and the tree needs a height to render — so
  // the first measurement is 0 and it stays 0 forever. A hardcoded height is wrong on
  // every viewport but the one it was chosen for, clipping the tree or padding the
  // panel with dead space.
  //
  // So the height is derived from the ROW COUNT — which is already known — capped
  // against the viewport. The panel is exactly as tall as its contents until it would
  // outgrow the window, and only then does the tree scroll internally.
  // Measured parent height for `fillHeight`. Follows the grid's ResizeObserver pattern:
  // a synchronous first measure so the first paint is already the right size (an
  // effect-time measure mounts Arborist at the wrong height, and it does not re-measure
  // its viewport on its own), then rAF-throttled updates so a panel drag coalesces to one
  // recompute per frame.
  //
  // The element is held in STATE via a callback ref, not a `useRef`, following the same
  // pattern `AppLayout` uses for the scroll container. A plain ref is a trap here: this
  // component early-returns a spinner while the hierarchy loads, so the wrapper does not
  // exist on first render, `ref.current` is null when the layout effect runs, and with only
  // `[fillHeight]` in the dependency list nothing ever re-runs it once the wrapper mounts.
  // The measured height stayed 0, and at height 0 the tree renders NOTHING — an empty panel
  // with a header, no error, no spinner, no rows.
  const [fillEl, setFillEl] = useState<HTMLDivElement | null>(null);
  const [measuredHeight, setMeasuredHeight] = useState(0);
  useLayoutEffect(() => {
    const el = fillEl;
    if (!fillHeight || !el) return;
    let frame = 0;
    const update = (next: number) => setMeasuredHeight((prev) => (prev === next ? prev : next));
    update(el.clientHeight);
    const observer = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect.height ?? el.clientHeight;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => update(Math.round(next)));
    });
    observer.observe(el);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [fillHeight, fillEl]);

  const [viewportCap, setViewportCap] = useState(() =>
    typeof window === 'undefined' ? 480 : Math.max(200, window.innerHeight - 260)
  );
  useEffect(() => {
    if (height !== undefined) return;
    const onResize = () => setViewportCap(Math.max(200, window.innerHeight - 260));
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [height]);

  const { isLoading } = useTreeRoots();
  const loadChildren = useLoadChildren();
  const { canDrop, executeMove, rename, createChild, recover } = useTreeCommands();
  const creating = useTreeStore((s) => s.creating);
  const showDeleted = useTreeStore((s) => s.showDeleted);
  const startCreate = useTreeStore((s) => s.startCreate);
  const cancelCreate = useTreeStore((s) => s.cancelCreate);
  const [menuNodeId, setMenuNodeId] = useState<NodeId | null>(null);

  const entities = useTreeStore((s) => s.entities);
  const roots = useTreeStore((s) => s.roots);
  const expanded = useTreeStore((s) => s.expanded);
  const toggleExpanded = useTreeStore((s) => s.toggleExpanded);

  // Memoized so Arborist is not handed a new array identity every render.
  const data = useMemo(
    () => projectTree({ entities, roots, creating, showDeleted }),
    [entities, roots, creating, showDeleted]
  );

  const callbacks = useMemo<TreeNodeRowCallbacks>(
    () => ({
      onRename: (id, name) => void rename(id, name),
      // Create in place: open the row, and load the branch so its children show with it.
      onCreateChild: (parentId) => {
        startCreate(parentId);
        const node = useTreeStore.getState().entities[parentId];
        if (node && !node.childrenLoaded) void loadChildren(parentId);
      },
      onDelete: (id) => handlers?.onDelete(id),
      onMove: (id) => handlers?.onMoveMenu(id),
      onRecover: (id) => (handlers ? handlers.onRecover(id) : void recover(id)),
      onLoadMore: (parentId) => void loadChildren(parentId, { more: true }),
      onActivate: (id) => onSelect?.(id),
      onCreateSubmit: (parentId, name) => void createChild(parentId, name),
      onCreateCancel: () => cancelCreate(),
      menuNodeId,
      onMenuOpenChange: (id, open) =>
        setMenuNodeId((current) => (open ? id : current === id ? null : current)),
    }),
    [
      rename,
      loadChildren,
      onSelect,
      handlers,
      recover,
      createChild,
      startCreate,
      cancelCreate,
      menuNodeId,
    ]
  );

  /** Expanding an unloaded branch is what triggers its fetch. */
  const handleToggle = useCallback(
    (id: string) => {
      if (isLoadMoreId(id)) return;
      toggleExpanded(id);
      const node = entities[id];
      if (node && !node.childrenLoaded) void loadChildren(id);
    },
    [entities, loadChildren, toggleExpanded]
  );

  const handleMove = useCallback(
    (args: { dragIds: string[]; parentId: string | null; index: number }) => {
      // The paging row is not a droppable target or a movable item.
      if (args.dragIds.some(isSyntheticId) || (args.parentId && isSyntheticId(args.parentId)))
        return;
      const state = useTreeStore.getState();
      const plan = planFromDrop(state, args);
      if (handlers) handlers.onMoveRequest(plan);
      else void executeMove(plan);
    },
    [executeMove, handlers]
  );

  const disableDrop = useCallback(
    (args: {
      parentNode: { id: string; isRoot?: boolean } | null;
      dragNodes: { id: string }[];
      index: number;
    }) => {
      // Must go through the adapter: a top-level drop arrives as Arborist's
      // synthetic root, and treating its id as a destination refuses every
      // top-level drop.
      const parentId = domainParentId(args.parentNode);
      const dragIds = args.dragNodes.map((n) => n.id).filter((id) => !isSyntheticId(id));
      if (dragIds.length === 0) return true;
      // Refusing here is what removes the insertion affordance, so an illegal drop
      // is never offered rather than being accepted and snapped back.
      return !canDrop({ dragIds, parentId, index: args.index });
    },
    [canDrop]
  );

  // Count what is actually drawn: the projection holds every LOADED branch, not every
  // OPEN one, so its length is the root count.
  const visibleRows = countVisibleRows(data, expanded);
  const treeHeight =
    height ??
    (fillHeight ? measuredHeight : Math.min(visibleRows * TREE_ROW_HEIGHT + 4, viewportCap));

  if (isLoading) {
    return (
      <div className="flex justify-center py-8" data-testid="tree-loading">
        <Spinner />
      </div>
    );
  }

  if (data.length === 0) {
    return (
      <p className="px-3 py-6 text-sm text-text-secondary" data-testid="tree-empty">
        {t('EMPTY')}
      </p>
    );
  }

  return (
    <div
      className={clsx(
        'min-h-0',
        // Arborist's row container carries `min-width: max-content`, so an indented
        // row grows to fit its content and ignores the container: a nested row
        // measured 298px inside a 230px panel. The row was not truncating at all —
        // the panel's overflow was clipping it, cutting a name mid-character with no
        // ellipsis and no sign that more text existed. Releasing that floor lets the
        // row respect the panel so the label ellipsizes properly; the full name stays
        // available in the row's tooltip.
        //
        // This gives up Arborist's horizontal scrolling for deep trees, which is the
        // right trade in a 240px sidebar — horizontally scrolling a navigation panel
        // to read a name is worse than truncating it.
        '[&_[role=treeitem]]:!min-w-0',
        // Only meaningful with `fillHeight`: the wrapper is what gets measured, so it has
        // to be the full panel height or it measures its own content instead.
        fillHeight && 'h-full',
        className
      )}
      data-testid="navigation-tree"
      ref={setFillEl}
      onKeyDown={(e) => {
        // The context-menu key and Shift+F10 open the focused row's actions menu: the same
        // menu a right click opens, so the keyboard loses nothing the pointer has.
        if (e.key !== 'ContextMenu' && !(e.shiftKey && e.key === 'F10')) return;
        const focused = treeRef.current?.focusedNode;
        if (!focused || isSyntheticId(focused.id)) return;
        e.preventDefault();
        setMenuNodeId(focused.id);
      }}
    >
      {/* Nothing to virtualize until the viewport has been measured; rendering at
          height 0 makes Arborist mount an empty list it never re-measures. */}
      {treeHeight > 0 && (
        <Tree<TreeProjectionNode>
          ref={treeRef}
          data={data}
          openByDefault={false}
          rowHeight={TREE_ROW_HEIGHT}
          height={treeHeight}
          width={width}
          indent={TREE_INDENT}
          selection={selectedId ?? undefined}
          disableMultiSelection={false}
          onToggle={handleToggle}
          onMove={handleMove}
          disableDrop={disableDrop}
          // Renaming and creation are driven by our own commands, so Arborist's
          // built-in edit/create affordances are deliberately not used.
          disableEdit
        >
          {(props) => <TreeNodeRow {...props} callbacks={callbacks} />}
        </Tree>
      )}
    </div>
  );
}

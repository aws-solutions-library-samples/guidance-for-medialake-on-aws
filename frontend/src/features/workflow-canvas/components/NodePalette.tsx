/**
 * NodePalette — API-driven node browser with server-side search,
 * category grouping, drag-to-canvas, and expandable sections.
 *
 * Fetches nodes via `useNodes()` React Query hook (GET /nodes).
 * Groups by the 9 backend categories in display order.
 * Search delegates to OpenSearch via the `search` filter param.
 */

import { memo, useState, useCallback, useEffect, useMemo, useRef } from 'react';
import {
  PackageX,
  Search,
  ChevronDown,
  ChevronRight,
  History,
  List,
  LayoutGrid,
} from 'lucide-react';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { Tooltip, Spinner, Input, Chip } from '@/shared/components/ui/primitives';
import { SidePanel } from '@/shared/components/SidePanel';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { clsx } from 'clsx';
import { useNodes } from '../api/nodeHooks';
import { toAddNodeSpec, readRecentNodeIds, RECENT_NODES_KEY } from '../utils/nodeSpec';

import type { NodeSummary, NodeCategory } from '../api/nodeTypes';
import { groupNodesByCategory } from '../utils/groupNodesByCategory';
import { setPaletteDragGhost } from '../utils/paletteDragGhost';
import {
  usePaletteDensity,
  usePalettePreferencesActions,
  type PaletteDensity,
} from '../store/palettePreferencesStore';
import { NodeVersionPicker } from './NodeVersionPicker';
import { NodePaletteHoverCard } from './NodePaletteHoverCard';
import { localizeSummary, useManifestLanguage } from '../utils/localizedManifestText';
import { BlocksSection } from './BlocksSection';

// Constants

/** Icon mapping for each category. */
const CATEGORY_ICONS: Record<NodeCategory, string> = {
  trigger: 'zap',
  media_processing: 'film',
  content_analysis: 'brain',
  content_generation: 'sparkles',
  data_transformation: 'shuffle',
  review: 'check-circle',
  entities: 'users',
  asset_operations: 'database',
  third_party_integration: 'plug',
  flow: 'workflow',
};

// Placeholder (not-yet-executable) node ids — shown in the palette for
// discoverability but not draggable onto the canvas because they have no
// runtime artifact (manifest artifact_path: null). `agent-workflow` is the
// reserved multi-step-agent shell; `agent-task` is NOT here (its agentcore
// runtime shipped and it runs end-to-end).
const PLACEHOLDER_NODE_IDS = new Set<string>(['agent-workflow']);

// NodePalette

interface NodePaletteProps {
  isOpen?: boolean;
  onToggle?: () => void;
}

export const NodePalette = memo(({ isOpen = true, onToggle }: NodePaletteProps) => {
  const { t } = useI18n('workflows');
  const [searchQuery, setSearchQuery] = useState('');
  const [expandedCategories, setExpandedCategories] = useState<Set<NodeCategory>>(
    new Set(['trigger', 'content_analysis'])
  );

  // Server-side search: pass search param to useNodes which hits OpenSearch
  const filters = useMemo(
    () => (searchQuery.trim() ? { search: searchQuery.trim() } : undefined),
    [searchQuery]
  );
  const { data: nodes, isLoading } = useNodes(filters);

  // Group fetched nodes by category in display order
  const groupedNodes = useMemo(() => groupNodesByCategory(nodes ?? []), [nodes]);

  // Recently used — the same handful of nodes account for most drops, so they
  // sit above the categories. Per browser (localStorage), last 8, refreshed
  // whenever a node reaches the canvas (drag, quick-add, or another tab).
  const [recentIds, setRecentIds] = useState<string[]>(() => readRecentNodeIds());
  useEffect(() => {
    const refresh = () => setRecentIds(readRecentNodeIds());
    window.addEventListener(RECENT_NODES_KEY, refresh);
    window.addEventListener('storage', refresh);
    return () => {
      window.removeEventListener(RECENT_NODES_KEY, refresh);
      window.removeEventListener('storage', refresh);
    };
  }, []);
  const recentNodes = useMemo(() => {
    const byId = new Map((nodes ?? []).map((n) => [n.nodeId, n]));
    return recentIds.map((id) => byId.get(id)).filter((n): n is NodeSummary => !!n);
  }, [recentIds, nodes]);

  const toggleCategory = useCallback((category: NodeCategory) => {
    setExpandedCategories((prev) => {
      const next = new Set(prev);
      if (next.has(category)) {
        next.delete(category);
      } else {
        next.add(category);
      }
      return next;
    });
  }, []);

  // Density toggle — persisted per user (localStorage store).
  const density = usePaletteDensity();
  const { toggleDensity } = usePalettePreferencesActions();

  const onDragStart = useCallback((event: React.DragEvent, node: NodeSummary) => {
    // Drag ghost matching the new node face (the node chassis).
    setPaletteDragGhost(event, {
      title: node.title,
      category: node.category,
      nodeId: node.nodeId,
      version: node.latestVersion,
    });
    // One spec builder for every way a node reaches the canvas (utils/nodeSpec).
    event.dataTransfer.setData('application/reactflow', JSON.stringify(toAddNodeSpec(node)));
    event.dataTransfer.effectAllowed = 'move';
  }, []);

  const body = (
    <div className="flex flex-col gap-2 p-2" data-onboarding="canvas-palette">
      {/* Search input — triggers server-side OpenSearch query */}
      <div className="flex items-center gap-1 px-1">
        <div className="relative flex-1">
          <Input
            size="sm"
            placeholder={t('CANVAS.SEARCH_NODES')}
            value={searchQuery}
            onChange={setSearchQuery}
            aria-label={t('CANVAS.SEARCH_NODES')}
            // The `/` hotkey (useCanvasCommands) focuses this field by attribute.
            data-canvas-search=""
          />
          <Search className="absolute right-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-text-secondary pointer-events-none" />
        </div>
        {/* Density toggle — list ↔ two-column grid. */}
        <button
          type="button"
          onClick={toggleDensity}
          aria-label={t('CANVAS.PALETTE_DENSITY_TOGGLE')}
          title={
            density === 'list' ? t('CANVAS.PALETTE_DENSITY_GRID') : t('CANVAS.PALETTE_DENSITY_LIST')
          }
          className="shrink-0 rounded-lg p-1.5 text-text-secondary transition-colors hover:bg-[var(--surface-bg-hover)] hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
        >
          {density === 'list' ? <LayoutGrid className="h-4 w-4" /> : <List className="h-4 w-4" />}
        </button>
      </div>

      {/* Loading state */}
      {isLoading && (
        <div className="flex items-center justify-center py-8">
          <Spinner size="md" label={t('CANVAS.LOADING_NODES')} />
        </div>
      )}

      {/* Empty state — no nodes at all */}
      {!isLoading && groupedNodes.length === 0 && !searchQuery && (
        <div className="text-center py-8 text-text-secondary">
          <PackageX className="w-8 h-8 mx-auto mb-2" />
          <p className="text-sm">{t('CANVAS.NO_NODES_AVAILABLE')}</p>
        </div>
      )}

      {/* Empty state — search returned nothing */}
      {!isLoading && groupedNodes.length === 0 && searchQuery && (
        <div className="text-center py-8 text-text-secondary">
          <Search className="w-8 h-8 mx-auto mb-2" />
          <p className="text-sm">{t('CANVAS.NO_SEARCH_RESULTS')}</p>
        </div>
      )}

      {/* Recently used — hidden while searching, where results are the point. */}
      {!isLoading && !searchQuery && recentNodes.length > 0 && (
        <div className="mb-1">
          <div className="flex items-center gap-2 px-2 py-1 text-xs font-medium text-text-secondary">
            <History className="w-3.5 h-3.5" />
            {t('CANVAS.RECENT_NODES')}
          </div>
          <div className={density === 'grid' ? 'grid grid-cols-2 gap-1 px-1' : 'space-y-0.5 px-1'}>
            {recentNodes.map((node) => (
              <NodeItem key={node.nodeId} node={node} onDragStart={onDragStart} density={density} />
            ))}
          </div>
        </div>
      )}

      {/* Saved blocks — the larger unit, so they come before the nodes they are
          made of. Filtered by the same search box. */}
      {!isLoading && <BlocksSection density={density} searchQuery={searchQuery} />}

      {/* Category sections */}
      {!isLoading && (
        <div className="space-y-1">
          {groupedNodes.map(({ category, nodes: categoryNodes }) => (
            <CategorySection
              key={category}
              category={category}
              nodes={categoryNodes}
              isExpanded={expandedCategories.has(category)}
              onToggle={() => toggleCategory(category)}
              onDragStart={onDragStart}
              density={density}
            />
          ))}
        </div>
      )}
    </div>
  );

  return (
    <SidePanel
      isOpen={isOpen}
      onToggle={onToggle ?? (() => {})}
      position="absolute"
      side="right"
      defaultWidth={256}
      minWidth={240}
      maxWidth={520}
      resizable
      elevated={false}
      insets={{ top: '1rem', bottom: '1rem', right: '1rem' }}
      ariaLabel={t('CANVAS.NODE_PALETTE')}
      expandLabel={t('ACCESSIBILITY.EXPAND_NODE_PALETTE')}
      collapseLabel={t('ACCESSIBILITY.COLLAPSE_NODE_PALETTE')}
      className="z-10"
    >
      {body}
    </SidePanel>
  );
});

NodePalette.displayName = 'NodePalette';

// CategorySection

interface CategorySectionProps {
  category: NodeCategory;
  nodes: NodeSummary[];
  isExpanded: boolean;
  onToggle: () => void;
  onDragStart: (event: React.DragEvent, node: NodeSummary) => void;
  density: PaletteDensity;
}

const CategorySection = memo(
  ({ category, nodes, isExpanded, onToggle, onDragStart, density }: CategorySectionProps) => {
    const { t } = useI18n('workflows');
    const categoryLabel = t(`NODES.CATEGORIES.${category.toUpperCase()}`);

    return (
      <div className="rounded-lg overflow-hidden">
        <button
          onClick={onToggle}
          className="w-full flex items-center gap-2 px-3 py-2 hover:bg-[var(--surface-bg-hover)] transition-colors rounded-lg"
          aria-expanded={isExpanded}
          aria-label={categoryLabel}
        >
          <DynamicIcon icon={CATEGORY_ICONS[category]} className="w-4 h-4 text-text-secondary" />
          <span className="flex-1 text-left text-sm font-medium text-text">{categoryLabel}</span>
          <span className="text-xs text-text-secondary">{nodes.length}</span>
          {isExpanded ? (
            <ChevronDown className="w-4 h-4 text-text-secondary" />
          ) : (
            <ChevronRight className="w-4 h-4 text-text-secondary" />
          )}
        </button>

        {isExpanded && (
          <div
            className={clsx(
              'pl-2 pr-1 pb-1',
              density === 'grid' ? 'grid grid-cols-2 gap-1' : 'space-y-0.5'
            )}
          >
            {nodes.map((node) => (
              <NodeItem key={node.nodeId} node={node} onDragStart={onDragStart} density={density} />
            ))}
          </div>
        )}
      </div>
    );
  }
);

CategorySection.displayName = 'CategorySection';

// NodeItem

interface NodeItemProps {
  node: NodeSummary;
  onDragStart: (event: React.DragEvent, node: NodeSummary) => void;
  density: PaletteDensity;
}

const NodeItem = memo(({ node, onDragStart, density }: NodeItemProps) => {
  const { t } = useI18n('workflows');
  // What the item draws, in the reader's language. Dragging hands over `node`, whose
  // English title names the step and its alias (display only).
  const { lang, appT } = useManifestLanguage();
  const shown = localizeSummary(node, lang, appT);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [anchorRect, setAnchorRect] = useState<DOMRect | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const openPicker = useCallback(
    (event: React.MouseEvent) => {
      // Don't bubble to any parent drag handlers
      event.stopPropagation();
      event.preventDefault();
      if (triggerRef.current) {
        setAnchorRect(triggerRef.current.getBoundingClientRect());
      }
      setPickerOpen(true);
      logger.debug('[NodePalette] Version picker opened', { nodeId: node.nodeId });
    },
    [node.nodeId]
  );

  const closePicker = useCallback(() => {
    setPickerOpen(false);
    setAnchorRect(null);
  }, []);

  const versionLabel = node.latestVersion || '—';

  // Placeholder nodes are visible in the palette (for discoverability) but NOT
  // placeable on the canvas — they have no runtime artifact yet. Gate on the
  // specific placeholder node ids, NOT on execution_pattern: the agentcore
  // runtime shipped, so agent-task is fully executable and placeable. Only the
  // reserved `agent-workflow` shell remains a placeholder (artifact_path: null).
  const isPlaceable = !PLACEHOLDER_NODE_IDS.has(node.nodeId);

  return (
    <>
      {/* Rich hover card: description, typed ports,
          version, preset availability. Reachable by keyboard focus too —
          RAC TooltipTrigger opens on focus as well as hover. */}
      <Tooltip
        delay={500}
        placement="left"
        content={
          isPlaceable ? (
            <NodePaletteHoverCard node={node} />
          ) : (
            <div className="max-w-xs p-1">
              <p className="font-medium text-text">{shown.displayTitle}</p>
              {(shown.summary || shown.description) && (
                <p className="text-xs text-text-secondary">{shown.summary || shown.description}</p>
              )}
              <p className="text-xs text-text-secondary italic">{t('CANVAS.NODE_COMING_SOON')}</p>
            </div>
          )
        }
      >
        <div
          draggable={isPlaceable}
          onDragStart={isPlaceable ? (e) => onDragStart(e, node) : undefined}
          aria-disabled={!isPlaceable}
          tabIndex={isPlaceable ? 0 : undefined}
          className={clsx(
            'group flex items-center gap-2 rounded-lg px-2 py-1.5 transition-colors',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
            isPlaceable
              ? 'cursor-grab hover:bg-[var(--surface-bg-hover)] active:cursor-grabbing'
              : 'cursor-not-allowed opacity-50',
            density === 'grid' && 'min-w-0'
          )}
        >
          <div className="w-6 h-6 rounded-md flex items-center justify-center flex-shrink-0 bg-[var(--color-primary)]/10">
            <DynamicIcon
              icon={node.icon || 'box'}
              className="w-3.5 h-3.5 text-[var(--color-primary)]"
            />
          </div>
          <span className="flex-1 text-xs text-text-secondary line-clamp-2 leading-tight break-words">
            {shown.displayTitle}
          </span>
          {/* Grid density is compact: the version chip lives in the hover card. */}
          {density === 'list' &&
            (isPlaceable ? (
              <Chip
                size="sm"
                variant={node.deprecated ? 'warning' : 'default'}
                aria-label={t('CANVAS.NODE_VERSION_LATEST', { version: versionLabel })}
              >
                {versionLabel}
              </Chip>
            ) : (
              <Chip size="sm" variant="default" aria-label={t('CANVAS.NODE_COMING_SOON')}>
                {t('CANVAS.NODE_COMING_SOON')}
              </Chip>
            ))}
          {isPlaceable && (
            <button
              ref={triggerRef}
              type="button"
              onClick={openPicker}
              onMouseDown={(e) => e.stopPropagation()}
              draggable={false}
              aria-label={t('CANVAS.NODE_VERSION_PICKER_OPEN', { title: shown.displayTitle })}
              aria-haspopup="dialog"
              aria-expanded={pickerOpen}
              className="p-0.5 rounded hover:bg-[var(--surface-bg-hover)] text-text-secondary focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:outline-none"
            >
              <History className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </Tooltip>

      {isPlaceable && (
        <NodeVersionPicker
          node={node}
          isOpen={pickerOpen}
          onClose={closePicker}
          anchorRect={anchorRect}
        />
      )}
    </>
  );
});

NodeItem.displayName = 'NodeItem';

/**
 * QuickAddPopover — "drop an edge on empty canvas, pick what comes next".
 *
 * When a connection drag ends on the pane rather than on a handle, this lists
 * the catalog nodes that have an input compatible with the dragged output,
 * anchored at the drop point. Picking one adds the node there and connects
 * the edge in a single undo step. It is the fastest way to build a pipeline
 * linearly, and it teaches the type system by showing only what fits.
 *
 * Compatibility uses the same rule the validator applies on a real connect
 * (`areTypesCompatible`), against each node's FIRST compatible input; the
 * edge is made to that input.
 */

import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { useNodes } from '../api/nodeHooks';
import type { NodeSummary } from '../api/nodeTypes';
import { getCategoryColor } from '../config/categoryColors';
import { canvasChromeClasses } from '../utils/canvasChrome';
import { areTypesCompatible } from '../utils/connectionValidator';

export interface QuickAddAnchor {
  /** Screen position of the drop, for placing the popover. */
  screen: { x: number; y: number };
  /** Canvas position of the drop, where the new node goes. */
  flow: { x: number; y: number };
  /** The output being connected. */
  source: { nodeId: string; handleId: string; dataTypes: string[] };
}

export interface QuickAddPopoverProps {
  anchor: QuickAddAnchor;
  onPick: (node: NodeSummary, inputName: string) => void;
  onClose: () => void;
}

/** The first input on `node` that accepts `types`, or undefined. */
export function firstCompatibleInput(node: NodeSummary, types: string[]): string | undefined {
  for (const inp of node.connections?.inputs ?? []) {
    if (areTypesCompatible(types, inp.types?.length ? inp.types : ['any'])) return inp.name;
  }
  return undefined;
}

export const QuickAddPopover = memo(({ anchor, onPick, onClose }: QuickAddPopoverProps) => {
  const { t } = useI18n('workflows');
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const { data: nodes, isLoading } = useNodes();

  const candidates = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (nodes ?? [])
      .map((n) => ({ node: n, input: firstCompatibleInput(n, anchor.source.dataTypes) }))
      .filter((c): c is { node: NodeSummary; input: string } => !!c.input && !c.node.deprecated)
      .filter((c) => !q || c.node.title.toLowerCase().includes(q) || c.node.nodeId.includes(q))
      .slice(0, 12);
  }, [nodes, anchor.source.dataTypes, query]);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  // Click outside / Escape closes.
  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
    };
  }, [onClose]);

  // Keep the panel on screen.
  const style = useMemo(() => {
    const w = 288;
    const h = 360;
    const x = Math.min(anchor.screen.x, window.innerWidth - w - 8);
    const y = Math.min(anchor.screen.y, window.innerHeight - h - 8);
    return { left: Math.max(8, x), top: Math.max(8, y), width: w };
  }, [anchor.screen]);

  const typeLabel = anchor.source.dataTypes.join(' | ');

  return (
    <div
      ref={rootRef}
      role="dialog"
      aria-label={t('CANVAS.QUICK_ADD_TITLE', { type: typeLabel })}
      className={clsx(
        canvasChromeClasses({ padding: 'none', rounded: 'lg' }),
        'fixed z-50 shadow-xl'
      )}
      style={style}
    >
      <div className="px-2 pt-2 text-[11px] font-medium text-text-secondary">
        {t('CANVAS.QUICK_ADD_TITLE', { type: typeLabel })}
      </div>
      <div className="relative m-2">
        <input
          ref={inputRef}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setActive(0);
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              e.preventDefault();
              setActive((a) => Math.min(a + 1, candidates.length - 1));
            } else if (e.key === 'ArrowUp') {
              e.preventDefault();
              setActive((a) => Math.max(a - 1, 0));
            } else if (e.key === 'Enter' && candidates[active]) {
              e.preventDefault();
              onPick(candidates[active].node, candidates[active].input);
            }
          }}
          placeholder={t('CANVAS.QUICK_ADD_SEARCH')}
          aria-label={t('CANVAS.QUICK_ADD_SEARCH')}
          className="w-full rounded-md border border-[var(--surface-border)] bg-wf-input-bg px-2 py-1 pr-7 text-xs text-wf-text-primary outline-none focus:border-[var(--color-primary)]"
        />
        <Search className="pointer-events-none absolute right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-text-secondary" />
      </div>
      <ul role="listbox" className="max-h-72 overflow-y-auto px-1 pb-1">
        {isLoading && (
          <li className="px-2 py-3 text-xs text-text-secondary">{t('CANVAS.LOADING_NODES')}</li>
        )}
        {!isLoading && candidates.length === 0 && (
          <li className="px-2 py-3 text-xs text-text-secondary">{t('CANVAS.QUICK_ADD_EMPTY')}</li>
        )}
        {candidates.map((c, i) => (
          <li key={c.node.nodeId} role="option" aria-selected={i === active}>
            <button
              type="button"
              onMouseEnter={() => setActive(i)}
              onClick={() => onPick(c.node, c.input)}
              className={clsx(
                'flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs',
                i === active ? 'bg-[var(--surface-bg-hover)] text-text' : 'text-text-secondary'
              )}
            >
              <span
                className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded"
                style={{ backgroundColor: getCategoryColor(c.node.category) }}
              >
                <DynamicIcon icon={c.node.icon} className="h-3 w-3 text-text-on-primary" />
              </span>
              <span className="min-w-0 flex-1 truncate">{c.node.title}</span>
              <span className="truncate font-mono text-[10px] text-text-tertiary">{c.input}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
});
QuickAddPopover.displayName = 'QuickAddPopover';

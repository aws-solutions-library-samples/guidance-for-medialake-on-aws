/**
 * RelationshipGraphModal — asset-centric 1-hop graph.
 *
 * Lazy `GET /entities/assets/{id}/graph` on open; SVG radial layout — this
 * asset centered, neighbors on a circle. Blue asset nodes · violet entity
 * nodes · labeled edges · dashed = time-anchored (OTIO range + confidence).
 * All/Assets/Entities filter re-queries via `kinds=`; Esc + backdrop close
 * come from the Dialog primitive. Asset nodes navigate on click.
 */

import { memo, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useAssetGraph } from '../../../api/graph';
import { layoutGraph, VIEW_H, VIEW_W } from './graph-layout';

export interface RelationshipGraphModalProps {
  assetId: string;
  isOpen: boolean;
  onClose: () => void;
}

type KindFilter = 'all' | 'asset' | 'entity';

const KIND_TO_PARAM: Record<KindFilter, string[]> = {
  // The center asset must always survive the server-side kind filter.
  all: [],
  asset: ['asset'],
  entity: ['asset', 'entity'],
};

export const RelationshipGraphModal = memo(function RelationshipGraphModal({
  assetId,
  isOpen,
  onClose,
}: RelationshipGraphModalProps) {
  const { t } = useI18n(['assets']);
  const navigate = useNavigate();
  const [filter, setFilter] = useState<KindFilter>('all');
  const { data: graph, isLoading } = useAssetGraph(assetId, KIND_TO_PARAM[filter], isOpen);

  const nodes = useMemo(() => layoutGraph(graph, assetId), [graph, assetId]);
  const nodeById = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);

  const filters: Array<{ id: KindFilter; label: string }> = [
    { id: 'all', label: t('DETAIL.SHELL.RELATED.GRAPH.FILTER_ALL') },
    { id: 'asset', label: t('DETAIL.SHELL.RELATED.GRAPH.FILTER_ASSETS') },
    { id: 'entity', label: t('DETAIL.SHELL.RELATED.GRAPH.FILTER_ENTITIES') },
  ];

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="xl"
      placement="center"
      aria-label={t('DETAIL.SHELL.RELATED.GRAPH.TITLE')}
    >
      <div className="flex flex-col gap-3" data-testid="relationship-graph-modal">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-extrabold text-text">
            {t('DETAIL.SHELL.RELATED.GRAPH.TITLE')}
          </h3>
          <span className="text-[10px] text-text-tertiary">
            {t('DETAIL.SHELL.RELATED.GRAPH.SUBTITLE')}
          </span>
          <span className="ml-auto flex items-center gap-1" role="group">
            {filters.map((f) => (
              <Button
                key={f.id}
                variant={filter === f.id ? 'primary' : 'ghost'}
                size="sm"
                onPress={() => setFilter(f.id)}
                className="h-6 min-w-0 rounded-full px-2.5 text-[10px]"
              >
                {f.label}
              </Button>
            ))}
          </span>
        </div>

        {isLoading && <p className="p-6 text-sm text-text-tertiary">{t('APP.LOADING')}</p>}
        {!isLoading && nodes.length <= 1 && (
          <p className="p-6 text-sm text-text-tertiary" data-testid="graph-empty">
            {t('DETAIL.SHELL.RELATED.GRAPH.EMPTY')}
          </p>
        )}

        {!isLoading && nodes.length > 1 && (
          <svg
            viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
            className="h-[480px] w-full"
            role="img"
            aria-label={t('DETAIL.SHELL.RELATED.GRAPH.TITLE')}
          >
            {/* Edges under nodes */}
            {graph?.edges.map((edge) => {
              const source = nodeById.get(edge.source);
              const target = nodeById.get(edge.target);
              if (!source || !target) return null;
              const midX = (source.x + target.x) / 2;
              const midY = (source.y + target.y) / 2;
              return (
                <g key={edge.id}>
                  <line
                    x1={source.x}
                    y1={source.y}
                    x2={target.x}
                    y2={target.y}
                    className={clsx(
                      'stroke-border',
                      edge.timeAnchored && 'stroke-secondary [stroke-dasharray:4_3]'
                    )}
                    strokeWidth={1.2}
                  />
                  <text
                    x={midX}
                    y={midY - 4}
                    textAnchor="middle"
                    className="fill-text-tertiary text-[7.5px] font-bold uppercase tracking-wider"
                  >
                    {edge.label}
                    {edge.confidence != null && ` · ${Math.round(edge.confidence * 100)}%`}
                  </text>
                </g>
              );
            })}
            {/* Nodes */}
            {nodes.map((node) => {
              const isAsset = node.kind === 'asset';
              const clickable = isAsset && !node.isCenter;
              return (
                <g
                  key={node.id}
                  transform={`translate(${node.x}, ${node.y})`}
                  className={clsx(clickable && 'cursor-pointer')}
                  role={clickable ? 'button' : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  aria-label={node.name ?? node.domainId}
                  data-node-kind={node.kind}
                  onClick={() =>
                    clickable &&
                    navigate({ to: '/assets/$assetId', params: { assetId: node.domainId } })
                  }
                  onKeyDown={(event) =>
                    clickable &&
                    (event.key === 'Enter' || event.key === ' ') &&
                    navigate({ to: '/assets/$assetId', params: { assetId: node.domainId } })
                  }
                >
                  <circle
                    r={node.isCenter ? 26 : 20}
                    className={clsx(
                      isAsset
                        ? 'fill-primary/25 stroke-primary'
                        : 'fill-secondary/20 stroke-secondary',
                      node.isCenter && 'stroke-2'
                    )}
                    strokeWidth={node.isCenter ? 2.2 : 1.4}
                  />
                  <text
                    y={node.isCenter ? 40 : 33}
                    textAnchor="middle"
                    className="fill-text text-[9.5px] font-bold"
                  >
                    {(node.name ?? node.domainId).slice(0, 24)}
                  </text>
                  <text
                    y={node.isCenter ? 50 : 43}
                    textAnchor="middle"
                    className="fill-text-tertiary text-[8px] font-semibold uppercase"
                  >
                    {node.kind}
                  </text>
                </g>
              );
            })}
          </svg>
        )}

        {/* Legend — colors always pair with text */}
        <div className="flex flex-wrap items-center gap-4 border-t border-border pt-2 text-[10px] text-text-tertiary">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-primary" aria-hidden="true" />
            {t('DETAIL.SHELL.RELATED.GRAPH.LEGEND_ASSET')}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-secondary" aria-hidden="true" />
            {t('DETAIL.SHELL.RELATED.GRAPH.LEGEND_ENTITY')}
          </span>
          <span>{t('DETAIL.SHELL.RELATED.GRAPH.LEGEND_DASHED')}</span>
        </div>
      </div>
    </Dialog>
  );
});

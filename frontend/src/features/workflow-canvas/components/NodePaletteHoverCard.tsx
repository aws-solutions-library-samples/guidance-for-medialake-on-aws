/**
 * NodePaletteHoverCard — Rich hover preview for palette items.
 *
 * Shows on hover/focus: description, typed input/output ports, current
 * version, and preset availability count. The preset facet reads the
 * per-node preset listing lazily — the card only mounts on
 * hover — and omits the row gracefully when the presets API is absent
 * (degrade, don't break).
 */

import { memo } from 'react';
import { ArrowRight, ArrowLeft, Package, Tag } from 'lucide-react';
import { Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useNodePresets } from '../api/presetHooks';
import { getCategoryColor } from '../config/categoryColors';
import { needsAndGives, toPort } from '../config/handleKinds';
import type { NodeSummary } from '../api/nodeTypes';
import { localizeSummary, useManifestLanguage } from '../utils/localizedManifestText';

interface NodePaletteHoverCardProps {
  node: NodeSummary;
}

export const NodePaletteHoverCard = memo(({ node: source }: NodePaletteHoverCardProps) => {
  const { t } = useI18n('workflows');
  const { lang, appT } = useManifestLanguage();
  const node = localizeSummary(source, lang, appT);

  // Preset availability count — lazy (card mounts on hover only) and
  // fail-soft: on API absence/error the row is simply omitted.
  const { data: presets } = useNodePresets(node.nodeId);
  const presetCount = presets?.length ?? 0;

  const inputs = node.connections?.inputs ?? [];
  const outputs = node.connections?.outputs ?? [];

  return (
    <div className="relative w-72 space-y-2.5 overflow-hidden p-3">
      {/* Category accent rail — matches the node chassis. */}
      <div
        aria-hidden
        className="absolute bottom-0 left-0 top-0 w-[3px]"
        style={{ backgroundColor: getCategoryColor(node.category) }}
      />

      {/* What it needs and what it gives — the node's contract in two lines,
          before the port list. A reader deciding whether to drag this node onto
          the canvas is asking exactly this, and the ports answer it only after
          they have been read and cross-referenced. */}
      {(inputs.length > 0 || outputs.length > 0) &&
        (() => {
          const contract = needsAndGives(
            inputs.map((i) => toPort(i as unknown as Parameters<typeof toPort>[0])),
            outputs.map((o) => toPort(o as unknown as Parameters<typeof toPort>[0]))
          );
          return (
            <dl className="space-y-0.5 text-[11px] leading-snug">
              <div className="flex gap-1.5">
                <dt className="flex-shrink-0 font-medium text-text-secondary">
                  {t('CANVAS.NODE_NEEDS')}
                </dt>
                <dd className="min-w-0 text-text">{contract.needs}</dd>
              </div>
              <div className="flex gap-1.5">
                <dt className="flex-shrink-0 font-medium text-text-secondary">
                  {t('CANVAS.NODE_GIVES')}
                </dt>
                <dd className="min-w-0 text-text">{contract.gives}</dd>
              </div>
            </dl>
          );
        })()}

      {/* Header: title + version */}
      <div className="flex items-center justify-between gap-2">
        <h4 className="truncate text-sm font-semibold text-text">{node.displayTitle}</h4>
        <Chip size="sm" variant="default" className="shrink-0 text-xs">
          {node.latestVersion}
        </Chip>
      </div>

      {/* Description */}
      {(node.summary || node.description) && (
        <p className="line-clamp-3 text-xs text-text-secondary">
          {node.summary || node.description}
        </p>
      )}

      {/* Typed ports */}
      {(inputs.length > 0 || outputs.length > 0) && (
        <div className="space-y-1.5">
          {inputs.length > 0 && (
            <div className="flex items-start gap-1.5">
              <ArrowRight
                className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary"
                aria-label={t('CANVAS.NODE_INPUTS')}
              />
              <div className="flex flex-wrap gap-1">
                {inputs.map((port) => (
                  <Chip key={port.name} size="sm" variant="soft" className="text-[10px]">
                    {port.label ?? port.name}
                    {port.types?.[0] && (
                      <span className="ml-0.5 text-text-secondary">{`(${port.types[0]})`}</span>
                    )}
                  </Chip>
                ))}
              </div>
            </div>
          )}
          {outputs.length > 0 && (
            <div className="flex items-start gap-1.5">
              <ArrowLeft
                className="mt-0.5 h-3.5 w-3.5 shrink-0 text-secondary"
                aria-label={t('CANVAS.NODE_OUTPUTS')}
              />
              <div className="flex flex-wrap gap-1">
                {outputs.map((port) => (
                  <Chip key={port.name} size="sm" variant="soft" className="text-[10px]">
                    {port.label ?? port.name}
                    {port.types?.[0] && (
                      <span className="ml-0.5 text-text-secondary">{`(${port.types[0]})`}</span>
                    )}
                  </Chip>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Footer: tags + preset count */}
      {(node.tags?.length > 0 || presetCount > 0) && (
        <div className="flex items-center justify-between border-t border-border pt-1">
          <div className="flex items-center gap-1">
            {node.tags?.slice(0, 3).map((tag) => (
              <span
                key={tag}
                className="inline-flex items-center gap-0.5 text-[10px] text-text-secondary"
              >
                <Tag className="h-2.5 w-2.5" />
                {tag}
              </span>
            ))}
          </div>
          {presetCount > 0 && (
            <span className="inline-flex items-center gap-0.5 text-[10px] text-accent">
              <Package className="h-3 w-3" />
              {t('CANVAS.PRESETS_AVAILABLE', { count: presetCount })}
            </span>
          )}
        </div>
      )}
    </div>
  );
});

NodePaletteHoverCard.displayName = 'NodePaletteHoverCard';

/**
 * The graph list's TYPE cell, for this feature's vocabulary.
 *
 * An **asset** node's `subtype` is a MEDIA type (`image`, `video`), not an entity type
 * — which is why the field is not called `entityType` — so it does not go through
 * `EntityTypeChip`, which would resolve it against the entity-type catalog, humanize
 * it and paint it a hashed identity hue, i.e. present a media type as though the
 * tenant had modelled it. The canvas can blur that line because nothing there claims
 * to be a type; a column headed "Type" cannot.
 *
 * Its own file because the shared surface reaches it through a `renderType` callback
 * built by `graphRendering.tsx`, and a hook and a component in one module is the
 * fast-refresh split this codebase already makes for its pure models.
 */

import type { GraphNode } from '@/shared/components/graph';

import { EntityTypeChip, humanizeSlug, type useEntityIdentityResolver } from '../identity';

export interface GraphTypeCellProps {
  node: GraphNode;
  resolveIdentity: ReturnType<typeof useEntityIdentityResolver>;
  assetKindLabel: string;
}

export function GraphTypeCell({ node, resolveIdentity, assetKindLabel }: GraphTypeCellProps) {
  if (node.kind === 'asset') {
    // Humanized, never the raw slug: a slug in a label is a leak of an internal
    // identifier, and the inbound type keys normalize no casing. This also keeps the
    // LABEL in agreement with the canvas, which already prints `humanizeSlug` beneath
    // an asset node — only the identity TREATMENT differs, deliberately.
    const media = (node.subtype ?? '').trim();
    return (
      <span
        data-testid="graph-list-asset-type"
        className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-micro-1 font-bold text-text-secondary ring-1 ring-surface-border"
      >
        {/* The kind prefix is sr-only; when there is no media type it becomes the
            VISIBLE text too, so it must not also be read as a prefix. */}
        {media === '' ? null : <span className="sr-only">{assetKindLabel}</span>}
        {media === '' ? assetKindLabel : humanizeSlug(media)}
      </span>
    );
  }

  const identity = resolveIdentity(node.subtype ?? '');
  return <EntityTypeChip identity={identity} size="sm" data-testid="graph-list-entity-type" />;
}

/**
 * How THIS feature paints and labels a graph node.
 *
 * The shared surface owns geometry and semantics; everything here is entity vocabulary
 * it deliberately does not know: the tenant's type catalog, the hashed identity hues,
 * and the rule that an asset's `subtype` is a media type and must not be dressed up as
 * a modelled entity type.
 *
 * One hook, used by both entity graph surfaces (the modal and the inline panel), so
 * the two cannot paint the same graph differently.
 */

import { useCallback } from 'react';
import type { ReactNode } from 'react';

import type { GraphNode, GraphNodePaint } from '@/shared/components/graph';
import { useI18n } from '@/i18n';

import { GraphTypeCell } from './GraphTypeCell';
import { identityGraphNode, useEntityIdentityResolver } from '../identity';

export interface EntityGraphRendering {
  paintNode: (node: GraphNode, isFocus: boolean) => GraphNodePaint;
  nodeSublabel: (node: GraphNode) => string;
  renderType: (node: GraphNode) => ReactNode;
}

export function useEntityGraphRendering(): EntityGraphRendering {
  const { t } = useI18n('entities');
  const resolveIdentity = useEntityIdentityResolver();

  const paintNode = useCallback(
    (node: GraphNode, isFocus: boolean) => identityGraphNode(node.subtype ?? '', isFocus),
    []
  );

  const nodeSublabel = useCallback(
    (node: GraphNode) => resolveIdentity(node.subtype ?? '').label,
    [resolveIdentity]
  );

  const renderType = useCallback(
    (node: GraphNode) => (
      <GraphTypeCell
        node={node}
        resolveIdentity={resolveIdentity}
        assetKindLabel={t('VIEW_RENDERER.GRAPH_LIST_ASSET_KIND')}
      />
    ),
    [resolveIdentity, t]
  );

  return { paintNode, nodeSublabel, renderType };
}

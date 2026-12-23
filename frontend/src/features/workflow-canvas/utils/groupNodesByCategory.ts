/**
 * Groups node summaries by category in display order.
 */

import type { NodeCategory, NodeSummary } from '../api/nodeTypes';

/** The 11 categories in display order matching the backend NodeCategory enum. */
const CATEGORY_DISPLAY_ORDER: NodeCategory[] = [
  'trigger',
  'media_processing',
  'content_analysis',
  'content_generation',
  'data_transformation',
  'review',
  'entities',
  'asset_operations',
  'collections',
  'third_party_integration',
  'flow',
];

/** Group nodes by category, preserving display order. */
export function groupNodesByCategory(
  nodes: NodeSummary[]
): Array<{ category: NodeCategory; nodes: NodeSummary[] }> {
  const map = new Map<NodeCategory, NodeSummary[]>();
  for (const node of nodes) {
    const list = map.get(node.category);
    if (list) {
      list.push(node);
    } else {
      map.set(node.category, [node]);
    }
  }
  return CATEGORY_DISPLAY_ORDER.filter((cat) => map.has(cat)).map((cat) => ({
    category: cat,
    nodes: map.get(cat)!,
  }));
}

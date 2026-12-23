/**
 * Category accent colors for the slim-rail node chassis.
 *
 * One accent color per backend node category, mirroring the existing
 * `handleColors` palette pattern so the rail, palette drag ghost, and
 * minimap all derive the same category identity color.
 */

/** Accent color per backend node category (11 categories). */
export const categoryColors: Record<string, string> = {
  trigger: '#f97316', // Orange
  media_processing: '#ef4444', // Red
  content_analysis: '#8b5cf6', // Purple
  content_generation: '#ec4899', // Pink
  data_transformation: '#eab308', // Yellow
  review: '#22c55e', // Green
  entities: '#10b981', // Emerald
  asset_operations: '#06b6d4', // Cyan
  collections: '#84cc16', // Lime
  third_party_integration: '#6366f1', // Indigo
  flow: '#64748b', // Slate
};

/** Fallback accent when a category is unknown (legacy/local categories). */
const DEFAULT_CATEGORY_COLOR = '#6366f1';

/** Resolve the accent color for a node category (backend category string). */
export function getCategoryColor(category: string | undefined): string {
  if (!category) return DEFAULT_CATEGORY_COLOR;
  return categoryColors[category] ?? DEFAULT_CATEGORY_COLOR;
}

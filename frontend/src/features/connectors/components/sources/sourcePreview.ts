/**
 * Pure helpers for the TAMS store preview:
 * what the player loads from a preview window, the caption that says what plays, and
 * which setting names the integration a wizard previews.
 */

import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import type { TamsLoad } from '@/shared/player';
import type { PreviewWindow } from '../../api/preview';

/** The player's TAMS load: a live `duration`, or the closed `timerange` on demand. */
export function previewLoad(window: PreviewWindow | null | undefined): TamsLoad | null {
  if (!window?.timerange || window.unplayable) return null;
  if (window.live && window.durationSeconds) return { duration: window.durationSeconds };
  return { timerange: window.timerange };
}

export type PreviewCaption =
  | { kind: 'live'; seconds: number }
  | { kind: 'whole'; seconds: number }
  | { kind: 'last'; seconds: number; totalSeconds: number };

/** What the caption says plays: live, the whole Source, or its last part. */
export function previewCaption(window: PreviewWindow | null | undefined): PreviewCaption | null {
  if (!window?.timerange || !window.durationSeconds) return null;
  const seconds = window.durationSeconds;
  if (window.live) return { kind: 'live', seconds };
  const total = window.spanSeconds ?? seconds;
  if (total <= seconds) return { kind: 'whole', seconds };
  return { kind: 'last', seconds, totalSeconds: total };
}

/** The integration a type's settings name (its first `integration_reference` setting). */
export function previewIntegrationId(
  parameters: readonly NodeFieldDescriptor[] | null | undefined,
  config: Record<string, unknown> | null | undefined
): string | null {
  const field = (parameters ?? []).find((candidate) => candidate.type === 'integration_reference');
  if (!field) return null;
  const value = config?.[field.name];
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

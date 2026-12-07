/**
 * previewCapability — decide whether (and how) a node's output previews.
 *
 * A node is preview-capable when its output handle types map to one of the
 * preview shapes (image, video, audio, text, structured). Flow/logic
 * and trigger nodes never map, so they never grow the preview region.
 */

import type { HandleConfig } from '../types';
import type { PreviewType } from '../components/NodeOutputPreview';

/** Data-type → preview shape, in priority order (richest first). */
const TYPE_PRIORITY: Array<{ match: (t: string) => boolean; preview: PreviewType }> = [
  { match: (t) => t === 'image', preview: 'image' },
  { match: (t) => t === 'video', preview: 'video' },
  // Audio has to be listed explicitly: it was absent, so an audio-only node
  // resolved to null here and never rendered a preview region at all, even
  // though the delivery API serves audio.
  { match: (t) => t === 'audio', preview: 'audio' },
  { match: (t) => t === 'media', preview: 'image' },
  { match: (t) => t === 'text', preview: 'text' },
  { match: (t) => t === 'json' || t === 'data', preview: 'structured' },
];

/**
 * Map a node's output handles to its preview shape, or null when the node
 * is not preview-capable (trigger/error/any/file/vector-only outputs).
 */
export function previewTypeForOutputs(outputs: HandleConfig[]): PreviewType | null {
  const allTypes = new Set<string>();
  for (const output of outputs) {
    for (const t of output.dataTypes ?? []) allTypes.add(t);
  }
  for (const { match, preview } of TYPE_PRIORITY) {
    for (const t of allTypes) {
      if (match(t)) return preview;
    }
  }
  return null;
}

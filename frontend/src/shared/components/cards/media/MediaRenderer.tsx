/**
 * MediaRenderer — registry dispatch for card media.
 *
 * Resolves the CARD_MEDIA_REGISTRY entry for the asset's type and renders
 * its component under the uniform props contract. Total: unknown types
 * fall back to the generic file icon.
 */

import { resolveMediaEntry, type CardMediaRendererProps } from './registry';

export type MediaRendererProps = CardMediaRendererProps;

export function MediaRenderer(props: MediaRendererProps) {
  const entry = resolveMediaEntry(props.data.type);
  const Renderer = entry.component;
  return <Renderer {...props} />;
}

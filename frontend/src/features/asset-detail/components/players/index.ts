/**
 * Players Components Barrel Export
 *
 * Note: Individual player components are loaded via dynamic import in player-registry.ts
 * to enable code splitting. Only the container and toolbar are exported directly.
 */

export { PlayerContainer } from './PlayerContainer';
export type { PlayerContainerProps } from './PlayerContainer';

// Note: Individual players (FallbackViewer, OmakaseVideoPlayer, etc.) are accessed
// through the player-registry.ts which uses React.lazy() for code splitting.
// Do not add direct exports here as it would defeat the purpose of lazy loading.

export { EmbeddedAssetPlayer } from './EmbeddedAssetPlayer';
export type { EmbeddedAssetPlayerProps } from './EmbeddedAssetPlayer';

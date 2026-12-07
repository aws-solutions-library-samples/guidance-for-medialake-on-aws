/**
 * Subtitle Player Barrel Export
 *
 * Note: SubtitleViewer is loaded via dynamic import in player-registry.ts to
 * enable code splitting. Direct exports are omitted to avoid static imports
 * that would prevent chunk separation.
 */

export type { default as SubtitleViewer } from './SubtitleViewer';
export * from './subtitleModel';

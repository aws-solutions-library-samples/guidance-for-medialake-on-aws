/**
 * Text Document Player Barrel Export
 *
 * Note: TextDocumentViewer is loaded via dynamic import in player-registry.ts
 * to enable code splitting. Direct exports are omitted to avoid static
 * imports that would prevent chunk separation.
 */

// Re-export types only - component is dynamically imported via player-registry
export type { default as TextDocumentViewer } from './TextDocumentViewer';

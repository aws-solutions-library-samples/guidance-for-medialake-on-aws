/**
 * shared/imaging/viewer-osd — public API.
 *
 * OpenSeadragon-backed implementation of the ViewerAdapter contract.
 * Import this module lazily (it pulls the OSD renderer): the asset-detail
 * player registry loads it through its lazy `image` entry.
 */

export { OsdViewer, type OsdViewerProps } from './OsdViewer';
export { createOsdAdapter } from './createOsdAdapter';

/**
 * Player Registry
 *
 * Maps asset types to their corresponding lazy-loaded player components.
 * Uses React.lazy for code splitting to optimize bundle size.
 *
 * @requirements 3.12, 14.1
 */

import { lazy, ComponentType } from 'react';
import type { AssetType } from '../types';
import type { PlayerProps } from '../types/player.types';

/**
 * Supported asset types for the player registry
 */
export type SupportedAssetType = AssetType;

/**
 * Player Registry mapping asset types to lazy-loaded components
 */
export const PLAYER_REGISTRY: Record<AssetType, ComponentType<PlayerProps>> = {
  video: lazy(() => import('../components/players/video/OmakaseVideoPlayer')),
  audio: lazy(() => import('../components/players/audio/OmakaseAudioPlayer')),
  image: lazy(() => import('../components/players/image/OsdImageViewer')),
  '3d': lazy(() => import('../components/players/model3d/BabylonViewer')),
  pdf: lazy(() => import('../components/players/pdf/PDFViewer')),
  cad: lazy(() => import('../components/players/fallback/FallbackViewer')), // CAD uses fallback for now
  vector: lazy(() => import('../components/players/fallback/FallbackViewer')), // Vector uses fallback for now
  code: lazy(() => import('../components/players/code/CodeViewer')),
  // Captions/subtitles (backend `timed_text`, legacy `caption`) and text
  // documents share the text viewer: it fetches asset.url and renders by the
  // proxy's actual format (markdown formatted, JSON pretty-printed, CSV as a
  // table, plain text with line numbers).
  // Subtitles get a TIME-based player: scrubbable timeline, speaker-coloured cue
  // list that follows the playhead, cues from the text.subtitles lane (client-side
  // parse of the proxy as fallback). The plain text viewer stays reachable via Raw.
  timed_text: lazy(() => import('../components/players/subtitle/SubtitleViewer')),
  text: lazy(() => import('../components/players/text/TextDocumentViewer')),
  archive: lazy(() => import('../components/players/archive/ArchiveViewer')),
  document: lazy(() => import('../components/players/fallback/FallbackViewer')),
  // Authoring projects reach a real viewer only via effectivePlayerType's
  // proxy-format routing (a Blender project's GLB proxy → the 3D viewer).
  // This entry is what a project WITHOUT a renderable proxy gets — Premiere/
  // AE/InDesign/FCP files, or a .blend whose pipeline has not run.
  project: lazy(() => import('../components/players/fallback/FallbackViewer')),
  unknown: lazy(() => import('../components/players/fallback/FallbackViewer')),
};

/**
 * Get the appropriate player component for an asset type
 *
 * @param type - Asset type
 * @returns Lazy-loaded player component
 */
export function getPlayerForAssetType(type: AssetType): ComponentType<PlayerProps> {
  return PLAYER_REGISTRY[type] || PLAYER_REGISTRY.unknown;
}

/**
 * Check if an asset type has a dedicated player
 *
 * @param type - Asset type
 * @returns Whether the type has a dedicated player (not fallback)
 */
export function hasDedicatedPlayer(type: AssetType): boolean {
  const dedicatedTypes: AssetType[] = [
    'video',
    'audio',
    'image',
    '3d',
    'pdf',
    'code',
    'archive',
    'timed_text',
  ];
  return dedicatedTypes.includes(type);
}

/**
 * Get display name for an asset type
 *
 * @param type - Asset type
 * @returns Human-readable display name
 */
export function getAssetTypeDisplayName(type: AssetType): string {
  const displayNames: Record<AssetType, string> = {
    video: 'Video',
    audio: 'Audio',
    image: 'Image',
    '3d': '3D Model',
    pdf: 'PDF Document',
    cad: 'CAD File',
    vector: 'Vector Graphics',
    code: 'Source Code',
    archive: 'Archive',
    document: 'Document',
    timed_text: 'Timed Text',
    text: 'Text Document',
    project: 'Project',
    unknown: 'Unknown',
  };
  return displayNames[type] || 'Unknown';
}

/**
 * Get file extensions associated with an asset type
 *
 * @param type - Asset type
 * @returns Array of file extensions
 */
export function getAssetTypeExtensions(type: AssetType): string[] {
  const extensions: Record<AssetType, string[]> = {
    video: ['.mp4', '.webm', '.mov', '.avi', '.mkv', '.m4v'],
    audio: ['.mp3', '.wav', '.ogg', '.flac', '.aac', '.m4a'],
    image: ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg', '.bmp', '.tiff'],
    '3d': ['.gltf', '.glb', '.obj', '.stl', '.fbx'],
    pdf: ['.pdf'],
    cad: ['.step', '.stp', '.iges', '.igs', '.ifc', '.dwg', '.dxf'],
    vector: ['.svg', '.ai', '.eps'],
    code: [
      '.js',
      '.ts',
      '.jsx',
      '.tsx',
      '.py',
      '.java',
      '.cpp',
      '.c',
      '.h',
      '.css',
      '.html',
      '.json',
      '.xml',
      '.yaml',
      '.yml',
      '.md',
    ],
    archive: ['.zip', '.tar', '.gz', '.rar', '.7z', '.tar.gz', '.tgz'],
    document: ['.doc', '.docx', '.txt', '.rtf', '.odt'],
    // Mirrors the S3 connector's STANDALONE_CAPTION_EXTENSIONS. .stl is absent from both:
    // the extension is shared by 3D meshes and EBU STL subtitles, and connector 3.3.0
    // decides which from the file header, so the asset type is authoritative for it.
    timed_text: [
      '.srt',
      '.vtt',
      '.ttml',
      '.dfxp',
      '.scc',
      '.smi',
      '.itt',
      '.sbv',
      '.lrc',
      '.ass',
      '.ssa',
      '.sub',
    ],
    // Text documents the default-text-pipeline proxies (html/xml render as
    // SOURCE in the viewer, never injected markup).
    text: ['.txt', '.md', '.csv', '.json', '.jsonl', '.html', '.xml'],
    // Mirrors the S3 connector's project extension map (.psd/.ai are NOT
    // projects there either — PSD is a self-contained image, AI a PDF).
    project: ['.blend', '.prproj', '.aep', '.indd', '.fcp'],
    unknown: [],
  };
  return extensions[type] || [];
}

/**
 * Determine asset type from MIME type
 *
 * @param mimeType - MIME type string
 * @returns Corresponding asset type
 */
export function getAssetTypeFromMimeType(mimeType: string): AssetType {
  const mimePrefix = mimeType.split('/')[0];
  const mimeSubtype = mimeType.split('/')[1];

  // Check by prefix
  if (mimePrefix === 'video') return 'video';
  if (mimePrefix === 'audio') return 'audio';
  if (mimePrefix === 'image') {
    if (mimeSubtype === 'svg+xml') return 'vector';
    return 'image';
  }

  // Check specific MIME types
  if (mimeType === 'application/pdf') return 'pdf';
  // Caption/subtitle tracks — before the generic text/ → code fallback.
  if (mimeType === 'text/vtt' || mimeType === 'application/x-subrip') return 'timed_text';
  if (
    mimeType === 'application/json' ||
    mimeType === 'text/javascript' ||
    mimeType === 'text/typescript'
  )
    return 'code';
  if (
    mimeType.includes('zip') ||
    mimeType.includes('tar') ||
    mimeType.includes('rar') ||
    mimeType.includes('7z')
  )
    return 'archive';
  if (mimeType.includes('gltf') || mimeType.includes('model')) return '3d';
  if (mimeType.includes('step') || mimeType.includes('iges') || mimeType.includes('ifc'))
    return 'cad';
  if (mimePrefix === 'text') return 'code';

  return 'unknown';
}

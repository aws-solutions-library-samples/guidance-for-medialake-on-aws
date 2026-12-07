/**
 * Curated preset libraries for the theme system.
 *
 * - 15 color schema presets
 * - 8 accent pair presets
 * - 10+ background presets
 */

import type { ColorSchemaPreset, AccentPairPreset, BackgroundPreset } from './theme-types';

// Color Schema Presets (~15 options)

export const COLOR_SCHEMA_PRESETS: readonly ColorSchemaPreset[] = [
  {
    id: 'default',
    name: 'COLOR_SCHEMAS.DEFAULT',
    description: 'COLOR_SCHEMAS.DEFAULT_DESC',
    colors: { primary: '', secondary: '', accent: '' }, // inherits from base theme
    swatch: ['', '', ''],
  },
  {
    id: 'corporate-blue',
    name: 'COLOR_SCHEMAS.CORPORATE_BLUE',
    description: 'COLOR_SCHEMAS.CORPORATE_BLUE_DESC',
    colors: { primary: '#1e40af', secondary: '#475569', accent: '#0ea5e9' },
    swatch: ['#1e40af', '#475569', '#0ea5e9'],
  },
  {
    id: 'forest',
    name: 'COLOR_SCHEMAS.FOREST',
    description: 'COLOR_SCHEMAS.FOREST_DESC',
    colors: { primary: '#166534', secondary: '#854d0e', accent: '#15803d' },
    swatch: ['#166534', '#854d0e', '#15803d'],
  },
  {
    id: 'sunset',
    name: 'COLOR_SCHEMAS.SUNSET',
    description: 'COLOR_SCHEMAS.SUNSET_DESC',
    colors: { primary: '#ea580c', secondary: '#db2777', accent: '#d97706' },
    swatch: ['#ea580c', '#db2777', '#d97706'],
  },
  {
    id: 'ocean',
    name: 'COLOR_SCHEMAS.OCEAN',
    description: 'COLOR_SCHEMAS.OCEAN_DESC',
    colors: { primary: '#0891b2', secondary: '#1d4ed8', accent: '#0d9488' },
    swatch: ['#0891b2', '#1d4ed8', '#0d9488'],
  },
  {
    id: 'midnight',
    name: 'COLOR_SCHEMAS.MIDNIGHT',
    description: 'COLOR_SCHEMAS.MIDNIGHT_DESC',
    colors: { primary: '#4338ca', secondary: '#7c3aed', accent: '#2563eb' },
    swatch: ['#4338ca', '#7c3aed', '#2563eb'],
  },
  {
    id: 'rose-gold',
    name: 'COLOR_SCHEMAS.ROSE_GOLD',
    description: 'COLOR_SCHEMAS.ROSE_GOLD_DESC',
    colors: { primary: '#be185d', secondary: '#b45309', accent: '#e11d48' },
    swatch: ['#be185d', '#b45309', '#e11d48'],
  },
  {
    id: 'slate',
    name: 'COLOR_SCHEMAS.SLATE',
    description: 'COLOR_SCHEMAS.SLATE_DESC',
    colors: { primary: '#334155', secondary: '#64748b', accent: '#0ea5e9' },
    swatch: ['#334155', '#64748b', '#0ea5e9'],
  },
  {
    id: 'lavender',
    name: 'COLOR_SCHEMAS.LAVENDER',
    description: 'COLOR_SCHEMAS.LAVENDER_DESC',
    colors: { primary: '#7c3aed', secondary: '#6366f1', accent: '#a855f7' },
    swatch: ['#7c3aed', '#6366f1', '#a855f7'],
  },
  {
    id: 'emerald',
    name: 'COLOR_SCHEMAS.EMERALD',
    description: 'COLOR_SCHEMAS.EMERALD_DESC',
    colors: { primary: '#059669', secondary: '#0d9488', accent: '#10b981' },
    swatch: ['#059669', '#0d9488', '#10b981'],
  },
  {
    id: 'cherry',
    name: 'COLOR_SCHEMAS.CHERRY',
    description: 'COLOR_SCHEMAS.CHERRY_DESC',
    colors: { primary: '#dc2626', secondary: '#9f1239', accent: '#f43f5e' },
    swatch: ['#dc2626', '#9f1239', '#f43f5e'],
  },
  {
    id: 'arctic',
    name: 'COLOR_SCHEMAS.ARCTIC',
    description: 'COLOR_SCHEMAS.ARCTIC_DESC',
    colors: { primary: '#0284c7', secondary: '#0369a1', accent: '#38bdf8' },
    swatch: ['#0284c7', '#0369a1', '#38bdf8'],
  },
  {
    id: 'copper',
    name: 'COLOR_SCHEMAS.COPPER',
    description: 'COLOR_SCHEMAS.COPPER_DESC',
    colors: { primary: '#92400e', secondary: '#78350f', accent: '#d97706' },
    swatch: ['#92400e', '#78350f', '#d97706'],
  },
  {
    id: 'electric',
    name: 'COLOR_SCHEMAS.ELECTRIC',
    description: 'COLOR_SCHEMAS.ELECTRIC_DESC',
    colors: { primary: '#7c3aed', secondary: '#ec4899', accent: '#06b6d4' },
    swatch: ['#7c3aed', '#ec4899', '#06b6d4'],
  },
  {
    id: 'monochrome',
    name: 'COLOR_SCHEMAS.MONOCHROME',
    description: 'COLOR_SCHEMAS.MONOCHROME_DESC',
    // Accent must sit above primary/secondary in visual weight; the previous
    // #111827 accent was darker than primary, inverting the hierarchy.
    colors: { primary: '#111827', secondary: '#6b7280', accent: '#374151' },
    swatch: ['#111827', '#6b7280', '#374151'],
  },
] as const;

// Accent Pair Presets (~8 options)
//
// NOTE ON PRECEDENCE: in theme-resolver, an accent pair is applied AFTER the
// color schema and overrides the schema's `primary` and `accent` (last write
// wins). Choosing both a schema and an accent pair keeps only the schema's
// `secondary`.

export const ACCENT_PAIR_PRESETS: readonly AccentPairPreset[] = [
  {
    id: 'blue-violet',
    name: 'ACCENT_PAIRS.BLUE_VIOLET',
    primary: '#3b82f6',
    complement: '#8b5cf6',
  },
  {
    id: 'pink-orange',
    name: 'ACCENT_PAIRS.PINK_ORANGE',
    primary: '#ec4899',
    complement: '#f97316',
  },
  { id: 'teal-amber', name: 'ACCENT_PAIRS.TEAL_AMBER', primary: '#14b8a6', complement: '#f59e0b' },
  { id: 'red-blue', name: 'ACCENT_PAIRS.RED_BLUE', primary: '#ef4444', complement: '#3b82f6' },
  {
    id: 'green-purple',
    name: 'ACCENT_PAIRS.GREEN_PURPLE',
    primary: '#22c55e',
    complement: '#a855f7',
  },
  { id: 'cyan-pink', name: 'ACCENT_PAIRS.CYAN_PINK', primary: '#06b6d4', complement: '#f472b6' },
  {
    id: 'indigo-emerald',
    name: 'ACCENT_PAIRS.INDIGO_EMERALD',
    primary: '#6366f1',
    complement: '#10b981',
  },
  {
    id: 'amber-violet',
    name: 'ACCENT_PAIRS.AMBER_VIOLET',
    primary: '#f59e0b',
    complement: '#8b5cf6',
  },
] as const;

// Background Presets (~11 options)

export const BACKGROUND_PRESETS: readonly BackgroundPreset[] = [
  {
    id: 'aurora-gradient',
    name: 'BACKGROUNDS.AURORA_GRADIENT',
    type: 'animated',
    value: 'AuroraBackground',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'neon-city',
    name: 'BACKGROUNDS.NEON_CITY',
    type: 'animated',
    value: 'NeonBackground',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'ocean-waves',
    name: 'BACKGROUNDS.OCEAN_WAVES',
    type: 'animated',
    value: 'WavesBackground',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'silk-flow',
    name: 'BACKGROUNDS.SILK_FLOW',
    type: 'animated',
    value: 'SilkBackground',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'slate-atmosphere',
    name: 'BACKGROUNDS.SLATE_ATMOSPHERE',
    type: 'gradient',
    // Two faint blue-gray washes over the theme background — quiet enough
    // for a login card, calm enough behind app chrome. Reads on both the
    // near-black and the cool-light slate base.
    value:
      'radial-gradient(1100px 700px at 15% -10%, rgba(76, 141, 255, 0.10), transparent 60%), radial-gradient(900px 620px at 85% 110%, rgba(100, 116, 139, 0.10), transparent 60%)',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'mist-veil',
    name: 'BACKGROUNDS.MIST_VEIL',
    type: 'gradient',
    // Soft morning-mist wash: a brighter cloud-blue drift at the top, a
    // faint horizon veil, and a whisper of cool gray low in the frame.
    // More open and inviting than slate-atmosphere, still near-static and
    // low-noise — elegant behind a login card, safe behind app chrome.
    value:
      'radial-gradient(1200px 800px at 20% -15%, rgba(147, 176, 220, 0.14), transparent 62%), linear-gradient(180deg, rgba(163, 186, 214, 0.06) 0%, transparent 34%), radial-gradient(1000px 700px at 82% 112%, rgba(126, 148, 176, 0.10), transparent 60%)',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'gradient-mesh',
    name: 'BACKGROUNDS.GRADIENT_MESH',
    type: 'gradient',
    value:
      'radial-gradient(ellipse at 20% 50%, rgba(120, 80, 200, 0.3), transparent 50%), radial-gradient(ellipse at 80% 50%, rgba(80, 200, 180, 0.3), transparent 50%)',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'deep-space',
    name: 'BACKGROUNDS.DEEP_SPACE',
    type: 'gradient',
    value: 'radial-gradient(ellipse at 50% 50%, rgba(30, 30, 80, 0.8), rgba(10, 10, 30, 1))',
    thumbnail: '',
    supportedModes: ['glass'],
  },
  {
    id: 'auto-solid',
    name: 'BACKGROUNDS.AUTO_SOLID',
    type: 'solid',
    value: '',
    thumbnail: '',
    supportedModes: ['solid'],
  },
  {
    id: 'custom-upload',
    name: 'BACKGROUNDS.CUSTOM_UPLOAD',
    type: 'custom',
    value: '',
    thumbnail: '',
    supportedModes: ['glass'],
    adminOnly: true,
  },
] as const;

// Lookup helpers

/** Map of color schema presets by ID */
export const COLOR_SCHEMA_MAP = new Map(COLOR_SCHEMA_PRESETS.map((p) => [p.id, p]));

/** Map of accent pair presets by ID */
export const ACCENT_PAIR_MAP = new Map(ACCENT_PAIR_PRESETS.map((p) => [p.id, p]));

/** Map of background presets by ID */
export const BACKGROUND_MAP = new Map(BACKGROUND_PRESETS.map((p) => [p.id, p]));

import type { ComponentType } from 'react';

/** The eight tile colours; the model and its generated schema are the source of truth. */
export type SpaceAccent =
  'teal' | 'amber' | 'violet' | 'rose' | 'coral' | 'blue' | 'green' | 'slate';

export interface SpaceHandle {
  kind: 'asset' | 'collection' | 'entity';
  route: string;
}

/**
 * A Space manifest as the sync step copied it (`space-manifest.json`). The shape is owned by
 * `SpaceManifest` in `shared_utilities/space_manifest.py`; a test holds this type's keys to
 * the generated schema's properties.
 */
export interface SpaceManifest {
  id: string;
  name: string;
  icon: string;
  description: string;
  version: string;
  entry: string;
  scopes: string[];
  handles: SpaceHandle[];
  example: boolean;
  accent: SpaceAccent;
  tagline: string;
}

export const MANIFEST_KEYS = [
  'id',
  'name',
  'icon',
  'description',
  'version',
  'entry',
  'scopes',
  'handles',
  'example',
  'accent',
  'tagline',
] as const satisfies readonly (keyof SpaceManifest)[];

/** A Space's strings: language code -> the nested keys of `locales/<language>.json`. */
export type SpaceLocales = Record<string, Record<string, unknown>>;

export interface LoadedSpace {
  manifest: SpaceManifest;
  Component: ComponentType;
  /**
   * True when the Space's entry module exports `perPageNotice = true`: its pages show the
   * missing-scope notice themselves (`PageScopeNotice`), so the shell shows none above them.
   */
  perPageNotice: boolean;
  /**
   * True when the entry module exports `fullHeight = true`: the Space draws its own `main`, and
   * the frame's area gives up that role.
   */
  fullHeight: boolean;
  /** The Space's own strings; empty when its folder has no `locales/`. */
  locales: SpaceLocales;
}

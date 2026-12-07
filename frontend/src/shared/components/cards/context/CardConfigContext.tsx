/**
 * CardConfigContext — grid-level card configuration.
 *
 * One provider per grid. Cards read config exclusively from this context,
 * never from the preferences store directly:
 *
 * - sizeMode 'user-adjustable' → reads cardPreferencesStore atomic selectors
 *   (the primary browsing surfaces, driven by the toolbar dropdowns)
 * - sizeMode 'fixed' → serves the provider's own fixedConfig; embedded grids
 *   (dashboard widgets, pickers, agent output) never touch global prefs
 *
 * This is what lets a widget's `small` cards coexist with the user's
 * `large` preference on the assets page.
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import {
  useCardSize,
  useAspectRatio,
  useThumbnailScale,
  useShowMetadata,
  useAssetFields,
} from '@/stores/cardPreferencesStore';
import { DEFAULT_VISIBLE_ASSET_FIELDS } from '../fields/registry';
import { resolveOrientation } from './orientation';
import type { CardConfig, CardOrientation, CardScreenContext } from '../types';

const CardConfigContext = createContext<CardConfig | null>(null);

export interface CardConfigProviderProps {
  screenContext: CardScreenContext;
  sizeMode?: 'user-adjustable' | 'fixed';
  /** Partial overrides when sizeMode='fixed'; unspecified keys use defaults. */
  fixedConfig?: Partial<Omit<CardConfig, 'screenContext'>>;
  /** Explicit orientation override (beats CONTEXT_ORIENTATION). */
  orientation?: CardOrientation;
  children: ReactNode;
}

const FIXED_DEFAULTS: Omit<CardConfig, 'screenContext' | 'orientation'> = {
  size: 'medium',
  aspectRatio: 'square',
  thumbnailScale: 'fit',
  showMetadata: true,
  visibleFields: [...DEFAULT_VISIBLE_ASSET_FIELDS],
  density: 'comfortable',
  interactionMode: 'full',
};

/** User-adjustable branch — its own component so store hooks only run there. */
function UserAdjustableProvider({
  screenContext,
  orientation,
  fixedConfig,
  children,
}: Omit<CardConfigProviderProps, 'sizeMode'>) {
  const size = useCardSize();
  const aspectRatio = useAspectRatio();
  const thumbnailScale = useThumbnailScale();
  const showMetadata = useShowMetadata();
  const visibleFields = useAssetFields();

  const config = useMemo<CardConfig>(
    () => ({
      ...FIXED_DEFAULTS,
      size,
      aspectRatio,
      thumbnailScale,
      showMetadata,
      visibleFields,
      // fixedConfig still lets a user-adjustable grid pin density etc.
      ...fixedConfig,
      orientation: resolveOrientation(screenContext, orientation ?? fixedConfig?.orientation),
      screenContext,
    }),
    [
      size,
      aspectRatio,
      thumbnailScale,
      showMetadata,
      visibleFields,
      fixedConfig,
      screenContext,
      orientation,
    ]
  );

  return <CardConfigContext.Provider value={config}>{children}</CardConfigContext.Provider>;
}

function FixedProvider({
  screenContext,
  orientation,
  fixedConfig,
  children,
}: Omit<CardConfigProviderProps, 'sizeMode'>) {
  const config = useMemo<CardConfig>(
    () => ({
      ...FIXED_DEFAULTS,
      ...fixedConfig,
      orientation: resolveOrientation(screenContext, orientation ?? fixedConfig?.orientation),
      screenContext,
    }),
    [fixedConfig, screenContext, orientation]
  );

  return <CardConfigContext.Provider value={config}>{children}</CardConfigContext.Provider>;
}

export function CardConfigProvider({
  sizeMode = 'user-adjustable',
  ...props
}: CardConfigProviderProps) {
  return sizeMode === 'fixed' ? (
    <FixedProvider {...props} />
  ) : (
    <UserAdjustableProvider {...props} />
  );
}

/**
 * The enclosing grid's card config. Throws outside a provider — every card
 * render site must declare its context.
 */
export function useCardConfig(): CardConfig {
  const config = useContext(CardConfigContext);
  if (!config) {
    throw new Error('useCardConfig must be used within a CardConfigProvider');
  }
  return config;
}

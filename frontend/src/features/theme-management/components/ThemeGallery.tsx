/**
 * ThemeGallery — grid of ThemePreviewCards in 3 sections:
 * Built-in Themes, Organization Themes, My Custom Themes.
 */

import { useMemo, useCallback } from 'react';
import { Plus } from 'lucide-react';
import { Button } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { resolveTheme } from '@/config/theme-resolver';
import {
  useActiveThemeId,
  useColorMode,
  useReduceEffects,
  useCustomProfiles,
  useAdminThemes,
  useOrgThemePolicy,
  useThemeActions,
  builtInThemes,
} from '@/stores/themeStore';
import { BUILT_IN_THEME_IDS } from '@/config/theme-types';
import type { BuiltInThemeId, ResolvedTheme } from '@/config/theme-types';
import { useThemePreview } from '../hooks/useThemePreview';
import { useThemeToast } from '../hooks/useThemeToast';
import { ThemePreviewCard } from './ThemePreviewCard';

interface ThemeGalleryProps {
  onEditProfile?: (profileId: string) => void;
  onCreateProfile?: (baseThemeId: BuiltInThemeId) => void;
}

export function ThemeGallery({ onEditProfile, onCreateProfile }: ThemeGalleryProps) {
  const { t } = useI18n(['settings', 'common']);
  const activeThemeId = useActiveThemeId();
  const colorMode = useColorMode();
  const reduceEffects = useReduceEffects();
  const customProfiles = useCustomProfiles();
  const adminThemes = useAdminThemes();
  const orgPolicy = useOrgThemePolicy();
  const actions = useThemeActions();
  const { preview, revert } = useThemePreview();
  const { showThemeChangedToast } = useThemeToast();

  // Pre-resolve all themes for cache warming
  const resolvedBuiltIns = useMemo(() => {
    const hidden = orgPolicy?.hiddenBuiltInThemes ?? [];
    return BUILT_IN_THEME_IDS.filter((id) => !hidden.includes(id)).map((id) => ({
      id,
      resolved: resolveTheme(
        { tier: 'builtin', theme: builtInThemes[id] },
        colorMode,
        reduceEffects
      ),
    }));
  }, [colorMode, reduceEffects, orgPolicy]);

  const resolvedAdminThemes = useMemo(() => {
    return adminThemes
      .filter((t) => t.isPublished)
      .map((at) => ({
        id: at.id,
        resolved: resolveTheme(
          { tier: 'admin', adminTheme: at, builtInThemes },
          colorMode,
          reduceEffects
        ),
      }));
  }, [adminThemes, colorMode, reduceEffects]);

  const resolvedCustomProfiles = useMemo(() => {
    return customProfiles.map((p) => ({
      id: p.id,
      profile: p,
      resolved: resolveTheme(
        { tier: 'custom', profile: p, builtInThemes },
        colorMode,
        reduceEffects
      ),
    }));
  }, [customProfiles, colorMode, reduceEffects]);

  const handleApplyBuiltIn = useCallback(
    (id: BuiltInThemeId, displayName: string) => {
      actions.selectBuiltInTheme(id);
      showThemeChangedToast(displayName);
    },
    [actions, showThemeChangedToast]
  );

  const handleApplyCustom = useCallback(
    (id: string, displayName: string) => {
      actions.selectCustomProfile(id);
      showThemeChangedToast(displayName);
    },
    [actions, showThemeChangedToast]
  );

  const handleApplyAdmin = useCallback(
    (id: string, displayName: string) => {
      actions.selectAdminTheme(id);
      showThemeChangedToast(displayName);
    },
    [actions, showThemeChangedToast]
  );

  const handleCloneBuiltIn = useCallback(
    (id: BuiltInThemeId) => {
      onCreateProfile?.(id);
    },
    [onCreateProfile]
  );

  const handleDeleteProfile = useCallback(
    (id: string) => {
      actions.deleteProfile(id);
    },
    [actions]
  );

  const handleHoverStart = useCallback(
    (resolved: ResolvedTheme) => {
      preview(
        resolved.tier === 'builtin'
          ? { tier: 'builtin', themeId: resolved.id as BuiltInThemeId }
          : resolved.tier === 'custom'
            ? {
                tier: 'custom',
                profile: customProfiles.find((p) => p.id === resolved.id)!,
              }
            : {
                tier: 'admin',
                adminTheme: adminThemes.find((t) => t.id === resolved.id)!,
              },
        colorMode,
        reduceEffects
      );
    },
    [preview, colorMode, reduceEffects, customProfiles, adminThemes]
  );

  const gridClasses = 'grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4';

  return (
    <div className="space-y-8">
      {/* Built-in Themes */}
      <section>
        <h3 className="text-lg font-semibold text-text mb-4">{t('THEME_GALLERY.BUILT_IN')}</h3>
        <div className={gridClasses}>
          {resolvedBuiltIns.map(({ id, resolved }) => (
            <ThemePreviewCard
              key={id}
              resolved={resolved}
              isActive={activeThemeId === id}
              tier="builtin"
              onApply={() => handleApplyBuiltIn(id, resolved.displayName)}
              onClone={() => handleCloneBuiltIn(id)}
              onHoverStart={() => handleHoverStart(resolved)}
              onHoverEnd={revert}
            />
          ))}
        </div>
      </section>

      {/* Organization Themes */}
      {resolvedAdminThemes.length > 0 && (
        <section>
          <h3 className="text-lg font-semibold text-text mb-4">{t('THEME_GALLERY.ORG_THEMES')}</h3>
          <div className={gridClasses}>
            {resolvedAdminThemes.map(({ id, resolved }) => (
              <ThemePreviewCard
                key={id}
                resolved={resolved}
                isActive={activeThemeId === id}
                tier="admin"
                onApply={() => handleApplyAdmin(id, resolved.displayName)}
                onClone={() => onCreateProfile?.((resolved as ResolvedTheme).id as BuiltInThemeId)}
                onHoverStart={() => handleHoverStart(resolved)}
                onHoverEnd={revert}
              />
            ))}
          </div>
        </section>
      )}

      {/* My Custom Themes */}
      <section>
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-lg font-semibold text-text">{t('THEME_GALLERY.MY_THEMES')}</h3>
          <Button variant="secondary" size="sm" onPress={() => onCreateProfile?.('aurora')}>
            <Plus className="w-4 h-4" />
            {t('THEME_GALLERY.CREATE_NEW')}
          </Button>
        </div>
        {resolvedCustomProfiles.length === 0 ? (
          <p className="text-sm text-text-secondary">{t('THEME_GALLERY.NO_CUSTOM_THEMES')}</p>
        ) : (
          <div className={gridClasses}>
            {resolvedCustomProfiles.map(({ id, resolved }) => (
              <ThemePreviewCard
                key={id}
                resolved={resolved}
                isActive={activeThemeId === id}
                tier="custom"
                onApply={() => handleApplyCustom(id, resolved.displayName)}
                onEdit={() => onEditProfile?.(id)}
                onDelete={() => handleDeleteProfile(id)}
                onHoverStart={() => handleHoverStart(resolved)}
                onHoverEnd={revert}
              />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

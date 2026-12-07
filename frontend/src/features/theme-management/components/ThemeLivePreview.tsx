/**
 * ThemeLivePreview — renders mock UI components inside an isolated container
 * with the editor's current theme settings applied via inline CSS variables.
 *
 * The container uses scoped inline styles so CSS variables do NOT leak to
 * the rest of the application. Mock elements reference semantic tokens
 * (var(--color-primary), var(--surface-bg), etc.) which resolve against
 * the inline CSS variables on the container.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { resolveToCSS } from '@/config/theme-resolver';
import type { ResolvedTheme } from '@/config/theme-types';

// Types

export interface ThemeLivePreviewProps {
  resolvedTheme: ResolvedTheme;
}

// ThemeLivePreview

export function ThemeLivePreview({ resolvedTheme }: ThemeLivePreviewProps) {
  const { t } = useI18n('settings');

  // Convert ResolvedTheme → CSS variable map → inline style object
  const scopedStyle = useMemo(() => {
    const cssVars = resolveToCSS(resolvedTheme);
    return cssVars as Record<string, string>;
  }, [resolvedTheme]);

  return (
    <div
      style={scopedStyle as React.CSSProperties}
      className="rounded-xl overflow-hidden border border-[var(--surface-border)]"
      data-testid="theme-live-preview"
    >
      {/* Background layer */}
      <div className="p-4 space-y-4" style={{ background: 'var(--color-background)' }}>
        {/* Mock Card */}
        <MockCard t={t} />

        {/* Mock Buttons */}
        <MockButtons t={t} />

        {/* Mock Input */}
        <MockInput t={t} />

        {/* Mock Sidebar Snippet */}
        <MockSidebar t={t} />

        {/* Mock Table Row */}
        <MockTableRow t={t} />
      </div>
    </div>
  );
}

// Mock sub-components (pure presentational, no interactivity)

interface MockProps {
  t: (key: string) => string;
}

function MockCard({ t }: MockProps) {
  return (
    <div
      className="rounded-lg border p-3 space-y-2"
      style={{
        background: 'var(--card-background, var(--surface-bg))',
        borderColor: 'var(--card-border, var(--surface-border))',
      }}
    >
      <div className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
        {t('LIVE_PREVIEW.CARD_TITLE')}
      </div>
      <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        {t('LIVE_PREVIEW.CARD_BODY')}
      </div>
    </div>
  );
}

function MockButtons({ t }: MockProps) {
  return (
    <div className="flex gap-2">
      <div
        className="px-3 py-1.5 rounded-lg text-xs font-medium"
        style={{
          background: 'var(--color-primary)',
          // Luminance-computed ink — hardcoded white failed on
          // light-primary themes (minimal/clouds).
          color: 'var(--color-text-on-primary)',
        }}
      >
        {t('LIVE_PREVIEW.PRIMARY_BUTTON')}
      </div>
      <div
        className="px-3 py-1.5 rounded-lg text-xs font-medium border"
        style={{
          background: 'transparent',
          borderColor: 'var(--surface-border)',
          color: 'var(--color-text)',
        }}
      >
        {t('LIVE_PREVIEW.GHOST_BUTTON')}
      </div>
    </div>
  );
}

function MockInput({ t }: MockProps) {
  return (
    <div
      className="rounded-lg border px-3 py-2 text-xs"
      style={{
        background: 'var(--panel-input-background, var(--surface-bg))',
        borderColor: 'var(--panel-input-border, var(--surface-border))',
        color: 'var(--color-text-secondary)',
      }}
    >
      {t('LIVE_PREVIEW.INPUT_PLACEHOLDER')}
    </div>
  );
}

function MockSidebar({ t }: MockProps) {
  return (
    <div
      className="rounded-lg border p-2 space-y-1"
      style={{
        background: 'var(--panel-background, var(--surface-bg))',
        borderColor: 'var(--panel-border, var(--surface-border))',
      }}
    >
      {/* Active nav item */}
      <div
        className="rounded-md px-2 py-1 text-xs font-medium"
        style={{
          background: 'var(--color-primary)',
          color: 'var(--color-text-on-primary)',
        }}
      >
        {t('LIVE_PREVIEW.NAV_DASHBOARD')}
      </div>
      {/* Inactive nav items */}
      <div
        className="rounded-md px-2 py-1 text-xs"
        style={{ color: 'var(--color-text-secondary)' }}
      >
        {t('LIVE_PREVIEW.NAV_ASSETS')}
      </div>
      <div
        className="rounded-md px-2 py-1 text-xs"
        style={{ color: 'var(--color-text-secondary)' }}
      >
        {t('LIVE_PREVIEW.NAV_SETTINGS')}
      </div>
    </div>
  );
}

function MockTableRow({ t }: MockProps) {
  return (
    <div
      className="rounded-lg border overflow-hidden"
      style={{
        borderColor: 'var(--dt-border-subtle, var(--surface-border))',
      }}
    >
      {/* Header */}
      <div
        className="flex gap-4 px-3 py-1.5 text-xs font-medium"
        style={{
          background: 'var(--dt-header-bg, var(--surface-bg))',
          color: 'var(--dt-text-secondary, var(--color-text-secondary))',
          borderBottom: '1px solid var(--dt-border-subtle, var(--surface-border))',
        }}
      >
        <span className="flex-1">{t('LIVE_PREVIEW.TABLE_NAME')}</span>
        <span className="w-16 text-right">{t('LIVE_PREVIEW.TABLE_STATUS')}</span>
      </div>
      {/* Row */}
      <div
        className="flex gap-4 px-3 py-1.5 text-xs"
        style={{
          background: 'var(--color-background)',
          color: 'var(--dt-text-primary, var(--color-text))',
        }}
      >
        <span className="flex-1">{t('LIVE_PREVIEW.TABLE_SAMPLE_NAME')}</span>
        <span className="w-16 text-right font-medium" style={{ color: 'var(--color-success)' }}>
          {t('LIVE_PREVIEW.TABLE_SAMPLE_STATUS')}
        </span>
      </div>
    </div>
  );
}

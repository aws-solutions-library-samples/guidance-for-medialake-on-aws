/**
 * ThemePreviewCard — individual card with mini-rendered preview.
 *
 * Supports hover-to-preview, click-to-apply, clone/edit/delete actions.
 * Uses scoped inline CSS variables for isolated preview rendering.
 */

import { useCallback, useRef } from 'react';
import { Check, Copy, Pencil, Trash2 } from 'lucide-react';
import { Surface, Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { resolveToCSSmemoized } from '@/config/theme-resolver';
import type { ResolvedTheme, ThemeTier } from '@/config/theme-types';

interface ThemePreviewCardProps {
  resolved: ResolvedTheme;
  isActive: boolean;
  tier: ThemeTier;
  onApply: () => void;
  onClone?: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
  onHoverStart?: () => void;
  onHoverEnd?: () => void;
}

export function ThemePreviewCard({
  resolved,
  isActive,
  tier,
  onApply,
  onClone,
  onEdit,
  onDelete,
  onHoverStart,
  onHoverEnd,
}: ThemePreviewCardProps) {
  const { t } = useI18n('common');
  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cssVars = resolveToCSSmemoized(resolved);

  // Convert CSS var map to inline style object
  const scopedStyle = Object.fromEntries(
    Object.entries(cssVars).map(([key, value]) => [key, value])
  ) as React.CSSProperties;

  const handleMouseEnter = useCallback(() => {
    hoverTimerRef.current = setTimeout(() => {
      onHoverStart?.();
    }, 50);
  }, [onHoverStart]);

  const handleMouseLeave = useCallback(() => {
    if (hoverTimerRef.current) {
      clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    onHoverEnd?.();
  }, [onHoverEnd]);

  // Solid-first themes (classic, brutalist) advertise their identity.
  const isSolidFirst = resolved.experience.surfaceStyle === 'solid';

  return (
    <Surface
      variant="card"
      hover
      className="cursor-pointer overflow-hidden"
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
      onClick={onApply}
      role="button"
      tabIndex={0}
      onKeyDown={(e: React.KeyboardEvent) => e.key === 'Enter' && onApply()}
      aria-label={resolved.displayName}
      aria-pressed={isActive}
    >
      {/* Scoped preview — inline CSS vars override globals within this div */}
      <div style={scopedStyle} className="rounded-t-xl overflow-hidden p-2 space-y-1">
        {/* Simulated sidebar + content */}
        <div className="flex gap-1 h-12">
          <div className="w-4 h-full rounded-sm" style={{ background: 'var(--color-surface)' }} />
          <div className="flex-1 space-y-1">
            <div className="h-3 w-full rounded-sm" style={{ background: 'var(--color-primary)' }} />
            <div
              className="h-6 w-full rounded-sm"
              style={{
                background: 'var(--surface-bg, var(--color-surface))',
              }}
            />
          </div>
        </div>
        {/* Color swatch bar */}
        <div className="flex gap-0.5">
          <div
            className="h-1.5 flex-1 rounded-full"
            style={{ background: 'var(--color-primary)' }}
          />
          <div
            className="h-1.5 flex-1 rounded-full"
            style={{ background: 'var(--color-secondary)' }}
          />
          <div
            className="h-1.5 flex-1 rounded-full"
            style={{ background: 'var(--color-accent)' }}
          />
        </div>
      </div>

      {/* Card footer */}
      <div className="p-2 flex items-center justify-between">
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="text-sm text-text font-medium truncate">{resolved.displayName}</span>
          {isActive && <Check className="w-3.5 h-3.5 text-[var(--color-primary)] shrink-0" />}
          {isSolidFirst && <Badge variant="default">{t('THEMES.SOLID_ONLY')}</Badge>}
        </div>

        {/* Action buttons */}
        <div
          className="flex gap-1"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          {onClone && (
            <button
              type="button"
              onClick={onClone}
              className="p-1 rounded hover:bg-[var(--surface-bg-hover)] text-text-secondary hover:text-text transition-colors"
              aria-label={t('THEME_PREVIEW.CLONE')}
            >
              <Copy className="w-3.5 h-3.5" />
            </button>
          )}
          {onEdit && tier === 'custom' && (
            <button
              type="button"
              onClick={onEdit}
              className="p-1 rounded hover:bg-[var(--surface-bg-hover)] text-text-secondary hover:text-text transition-colors"
              aria-label={t('THEME_PREVIEW.EDIT')}
            >
              <Pencil className="w-3.5 h-3.5" />
            </button>
          )}
          {onDelete && tier === 'custom' && (
            <button
              type="button"
              onClick={onDelete}
              className="p-1 rounded hover:bg-[var(--surface-bg-hover)] text-danger transition-colors"
              aria-label={t('THEME_PREVIEW.DELETE')}
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>
    </Surface>
  );
}

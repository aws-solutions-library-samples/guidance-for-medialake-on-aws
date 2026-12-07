/**
 * AdminThemeList — tabular list of admin-created themes with status badges
 * and action buttons (Edit, Delete, Set as Default, Publish toggle).
 *
 * Uses RAC primitives (Button, Dialog, Switch, Badge, Surface) and semantic
 * tokens. All user-facing strings go through `useI18n('settings')`.
 *
 * Actions are wired to callback props — the parent component (OrgThemeSettings)
 * connects them to Config Service API hooks.
 */

import { useState, useCallback } from 'react';
import { useI18n } from '@/i18n';
import { Surface, Button, Dialog, Switch, Badge } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils';
import type { AdminTheme } from '@/config/theme-types';

// Types

export interface AdminThemeListProps {
  themes: AdminTheme[];
  onEdit: (id: string) => void;
  onDelete: (id: string) => void;
  onPublish: (id: string, publish: boolean) => void;
  onSetDefault: (id: string) => void;
}

// AdminThemeList

export function AdminThemeList({
  themes,
  onEdit,
  onDelete,
  onPublish,
  onSetDefault,
}: AdminThemeListProps) {
  const { t } = useI18n('settings');
  const [deleteTarget, setDeleteTarget] = useState<AdminTheme | null>(null);

  const handleDeleteConfirm = useCallback(() => {
    if (deleteTarget) {
      onDelete(deleteTarget.id);
      setDeleteTarget(null);
    }
  }, [deleteTarget, onDelete]);

  const handleDeleteCancel = useCallback(() => {
    setDeleteTarget(null);
  }, []);

  if (themes.length === 0) {
    return (
      <div className="py-8 text-center text-[var(--color-text-secondary)] text-sm">
        {t('ADMIN_THEME_LIST.NO_THEMES')}
      </div>
    );
  }

  return (
    <>
      <Surface variant="card">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-[var(--surface-border)]">
                <Th>{t('ADMIN_THEME_LIST.COL_NAME')}</Th>
                <Th>{t('ADMIN_THEME_LIST.COL_BASE_THEME')}</Th>
                <Th>{t('ADMIN_THEME_LIST.COL_STATUS')}</Th>
                <Th>{t('ADMIN_THEME_LIST.COL_CREATED')}</Th>
                <Th>{t('ADMIN_THEME_LIST.COL_CREATOR')}</Th>
                <Th align="right">{t('ADMIN_THEME_LIST.COL_ACTIONS')}</Th>
              </tr>
            </thead>
            <tbody>
              {themes.map((theme) => (
                <ThemeRow
                  key={theme.id}
                  theme={theme}
                  t={t}
                  onEdit={onEdit}
                  onDelete={setDeleteTarget}
                  onPublish={onPublish}
                  onSetDefault={onSetDefault}
                />
              ))}
            </tbody>
          </table>
        </div>
      </Surface>

      {/* Delete confirmation dialog */}
      <Dialog isOpen={deleteTarget !== null} onClose={handleDeleteCancel} size="sm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('ADMIN_THEME_LIST.DELETE_CONFIRM_TITLE')}
        </h2>
        <p className="mt-2 text-[var(--color-text-secondary)] text-sm">
          {t('ADMIN_THEME_LIST.DELETE_CONFIRM_MESSAGE', {
            name: deleteTarget?.name ?? '',
          })}
        </p>
        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={handleDeleteCancel}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="danger" onPress={handleDeleteConfirm}>
            {t('ADMIN_THEME_LIST.DELETE')}
          </Button>
        </div>
      </Dialog>
    </>
  );
}

// Sub-components

function Th({ children, align = 'left' }: { children: React.ReactNode; align?: 'left' | 'right' }) {
  return (
    <th
      className={`px-4 py-3 font-medium text-[var(--color-text-secondary)] whitespace-nowrap ${
        align === 'right' ? 'text-right' : 'text-left'
      }`}
    >
      {children}
    </th>
  );
}

interface ThemeRowProps {
  theme: AdminTheme;
  t: (key: string, options?: Record<string, unknown>) => string;
  onEdit: (id: string) => void;
  onDelete: (theme: AdminTheme) => void;
  onPublish: (id: string, publish: boolean) => void;
  onSetDefault: (id: string) => void;
}

function ThemeRow({ theme, t, onEdit, onDelete, onPublish, onSetDefault }: ThemeRowProps) {
  const createdDate = formatDate(theme.createdAt);

  return (
    <tr className="border-b border-[var(--surface-border)] last:border-b-0 hover:bg-[var(--surface-bg-hover)] transition-colors">
      {/* Name */}
      <td className="px-4 py-3 font-medium text-[var(--color-text)] whitespace-nowrap">
        <div className="flex items-center gap-2">
          {theme.name}
          {theme.isDefault && <Badge variant="primary">{t('ADMIN_THEME_LIST.IS_DEFAULT')}</Badge>}
        </div>
      </td>

      {/* Base Theme */}
      <td className="px-4 py-3 text-[var(--color-text-secondary)] whitespace-nowrap capitalize">
        {theme.baseThemeId}
      </td>

      {/* Status */}
      <td className="px-4 py-3 whitespace-nowrap">
        <Badge variant={theme.isPublished ? 'success' : 'default'}>
          {theme.isPublished
            ? t('ADMIN_THEME_LIST.STATUS_PUBLISHED')
            : t('ADMIN_THEME_LIST.STATUS_DRAFT')}
        </Badge>
      </td>

      {/* Created */}
      <td className="px-4 py-3 text-[var(--color-text-secondary)] whitespace-nowrap">
        {createdDate}
      </td>

      {/* Creator */}
      <td className="px-4 py-3 text-[var(--color-text-secondary)] whitespace-nowrap">
        {theme.createdBy}
      </td>

      {/* Actions */}
      <td className="px-4 py-3 whitespace-nowrap">
        <div className="flex items-center justify-end gap-2">
          <Switch
            isSelected={theme.isPublished}
            onChange={(isSelected) => onPublish(theme.id, isSelected)}
            aria-label={theme.isPublished ? t('ADMIN_THEMES.UNPUBLISH') : t('ADMIN_THEMES.PUBLISH')}
          />

          <Button variant="ghost" size="sm" onPress={() => onSetDefault(theme.id)}>
            {t('ADMIN_THEME_LIST.SET_AS_DEFAULT')}
          </Button>

          <Button variant="ghost" size="sm" onPress={() => onEdit(theme.id)}>
            {t('ADMIN_THEME_LIST.EDIT')}
          </Button>

          <Button variant="danger" size="sm" onPress={() => onDelete(theme)}>
            {t('ADMIN_THEME_LIST.DELETE')}
          </Button>
        </div>
      </td>
    </tr>
  );
}

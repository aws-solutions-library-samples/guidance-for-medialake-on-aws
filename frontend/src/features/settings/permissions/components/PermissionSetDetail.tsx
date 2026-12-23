/**
 * PermissionSetDetail
 *
 * 3-column layout (70/30) with editable header, system set warning,
 * permission matrix, and sidebar panels. Handles 409 conflict on save.
 */

import { useState, useCallback } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Button, Input, Spinner, Dialog, toast } from '@/shared/components/ui/primitives';
import { ArrowLeft, AlertTriangle } from 'lucide-react';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { usePermission, Actions, Subjects } from '@/authorization';
import { SYSTEM_PERMISSION_SET_IDS } from '../constants';
import { usePermissionSet, useUpdatePermissionSet } from '../hooks/usePermissionSetHooks';
import { usePermissionMatrix } from '../hooks/usePermissionMatrix';
import { useUnsavedChangesGuard } from '../hooks/useUnsavedChangesGuard';
import { SystemSetBadge } from './SystemSetBadge';
import { ContextualActionBar } from './ContextualActionBar';
import { PermissionMatrix } from './PermissionMatrix';
import { TeamAssignmentPanel } from './TeamAssignmentPanel';
import { UserAssignmentPanel } from './UserAssignmentPanel';
import { EffectivePermissionsPanel } from './EffectivePermissionsPanel';

interface PermissionSetDetailProps {
  permissionSetId: string;
}

export function PermissionSetDetail({ permissionSetId }: PermissionSetDetailProps) {
  const { t } = useI18n(['permissions', 'common']);
  const navigate = useNavigate();
  const { can } = usePermission();
  const { data: psData, isLoading, error } = usePermissionSet(permissionSetId);
  const updatePS = useUpdatePermissionSet();

  const [editName, setEditName] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [search, setSearch] = useState('');
  const [conflictOpen, setConflictOpen] = useState(false);

  const ps = psData as import('../types').PermissionSet | undefined;
  const isSystem = ps
    ? (SYSTEM_PERMISSION_SET_IDS as readonly string[]).includes(ps.permissionSetId)
    : false;

  // Access rule: a system/platform set is read-only for a tenant actor but
  // EDITABLE for a platform-authority holder. Platform authority is derived
  // ONLY from the shared authorization mirror — the `Platform`
  // plane subject — never by re-decoding `custom:permissions` or hand-rolling
  // `scopes.includes('platform.*')`. The mirror never over-grants: a tenant
  // `*:*` is subtracted from the platform plane by the 2.8 carve-out, so it
  // does NOT unlock system-set editing (mirrors the backend guard).
  const hasPlatformAuthority = can(Actions.MANAGE, Subjects.PLATFORM);
  const readOnly = (isSystem && !hasPlatformAuthority) || ps?.status === 'archived';

  // Mirror the backend platform self-escalation guard: a set
  // that grants any `platform` / `platform.*` capability is guarded server-side
  // (the assigner must already hold the scope), so the user-assignment
  // affordance is disabled with a clear message rather than offering an
  // assignment the backend would reject.
  const isPlatformGranting = ps
    ? Object.entries(ps.permissions).some(([key, granted]) => {
        if (!granted) return false;
        const resource = key.split(':', 1)[0];
        return resource === 'platform' || resource.startsWith('platform.');
      })
    : false;

  // A set may grant the global wildcard ``*:*`` (and/or the platform carve-out
  // ``platform.*:*``). Those keys map to NO concrete resource:action row, so the
  // permit-only matrix would render entirely blank for e.g. the Admin set even
  // though it grants everything. Detect them and show an explicit "full access"
  // summary instead of a misleading empty grid.
  const grantsAll = !!ps?.permissions?.['*:*'];
  const grantsPlatform = !!ps?.permissions?.['platform.*:*'] || !!ps?.permissions?.['platform:*'];
  const isFullAccess = grantsAll || grantsPlatform;

  const matrix = usePermissionMatrix({
    initialPermissions: ps?.permissions ?? {},
  });

  // Sync name/description when data loads
  const [syncedVersion, setSyncedVersion] = useState<string | null>(null);
  const psVersionKey = ps ? `${ps.permissionSetId}:${ps.version}` : null;
  if (ps && psVersionKey !== syncedVersion) {
    setSyncedVersion(psVersionKey);
    setEditName(ps.name);
    setEditDescription(ps.description);
    matrix.resetInitial(ps.permissions);
  }

  const isDirty =
    matrix.isDirty || (ps ? editName !== ps.name || editDescription !== ps.description : false);

  const guard = useUnsavedChangesGuard({
    isDirty,
    onConfirmNavigation: () => matrix.discard(),
  });

  const handleBack = useCallback(() => {
    guard.requestNavigation(() => navigate({ to: '/settings/permissions' }));
  }, [guard, navigate]);

  const handleSave = useCallback(() => {
    if (!ps) return;
    const updates: Record<string, unknown> = {};
    if (editName !== ps.name) updates.name = editName;
    if (editDescription !== ps.description) updates.description = editDescription;
    // Permit-only: send the full set of currently-granted (true) capabilities.
    // A full-map replace (not a merge with the old map) guarantees de-selected
    // capabilities are omitted and no `false` entry is ever persisted.
    if (matrix.isDirty) updates.permissions = matrix.getGrantedPermissions();

    updatePS.mutate(
      { id: ps.permissionSetId, data: updates },
      {
        onSuccess: () => {
          toast.success(t('PERMISSION_SETS.SAVE_SUCCESS'));
        },
        onError: (err) => {
          if (ApiError.isApiError(err) && err.status === 409) {
            setConflictOpen(true);
          } else if (ApiError.isApiError(err) && err.status === 403) {
            // Defense in depth: if a non-platform edit somehow reaches the
            // backend it returns 403. Surface the shared
            // "requires platform authority" message, not a raw error.
            logger.warn('[PermissionSetDetail] Save denied — platform authority required', {
              error: err,
            });
            toast.error(t('SYSTEM_SETS.EDIT_FORBIDDEN'));
          } else {
            logger.error('[PermissionSetDetail] Save failed', { error: err });
            toast.error(t('PERMISSION_SETS.SAVE_ERROR'));
          }
        },
      }
    );
  }, [ps, editName, editDescription, matrix, updatePS, t]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error || !ps) {
    return (
      <div className="text-center py-24">
        <p className="text-lg text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
        <Button
          variant="ghost"
          onPress={() => navigate({ to: '/settings/permissions' })}
          className="mt-4"
        >
          <ArrowLeft className="w-4 h-4 mr-1.5" />
          {t('common:ACTIONS.BACK')}
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center gap-4">
        <Button variant="ghost" size="sm" onPress={handleBack}>
          <ArrowLeft className="w-4 h-4" />
        </Button>
        <div className="flex-1 min-w-0">
          {readOnly ? (
            <div className="flex items-center gap-2">
              <h1 className="text-xl font-semibold text-[var(--color-text)] truncate">{ps.name}</h1>
              {isSystem && <SystemSetBadge />}
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <Input
                value={editName}
                onChange={(v) => setEditName(v)}
                className="text-xl font-semibold flex-1 min-w-0"
                aria-label={t('common:LABELS.NAME')}
              />
              {/* Keep the badge visible even when a platform holder is editing a
                  system set — it stays an informational marker. */}
              {isSystem && <SystemSetBadge />}
            </div>
          )}
          {readOnly ? (
            <p className="text-sm text-[var(--color-text-secondary)] mt-1">{ps.description}</p>
          ) : (
            <Input
              value={editDescription}
              onChange={(v) => setEditDescription(v)}
              className="mt-1 text-sm"
              placeholder={t('PERMISSION_SETS.DESCRIPTION_PLACEHOLDER')}
              aria-label={t('common:LABELS.DESCRIPTION')}
            />
          )}
        </div>
      </div>

      {/* System set warning — informational for tenants (read-only), and a
          "you are editing a platform-governed set" notice for platform holders. */}
      {isSystem && (
        <div className="flex items-center gap-2 rounded-lg bg-[var(--color-primary)]/10 border border-[var(--color-primary)]/30 px-4 py-2.5">
          <AlertTriangle className="w-4 h-4 text-[var(--color-primary)] shrink-0" />
          <span className="text-sm text-[var(--color-text)]">
            {hasPlatformAuthority
              ? t('SYSTEM_SETS.PLATFORM_EDIT_NOTICE')
              : t('SYSTEM_SETS.WARNING')}
          </span>
        </div>
      )}

      {/* Action bar */}
      <ContextualActionBar
        isDirty={isDirty}
        changeCount={matrix.changeCount}
        onUndo={matrix.undo}
        onDiscard={matrix.discard}
        onSave={handleSave}
        isSaving={updatePS.isPending}
        search={search}
        onSearchChange={setSearch}
        status={ps.status}
        updatedAt={ps.updatedAt}
      />

      {/* Full-access summary — a set granting ``*:*`` (and/or the platform
          carve-out) covers everything, so the permit-only matrix would look
          empty. Surface the real grant explicitly instead. */}
      {isFullAccess && (
        <div className="rounded-lg bg-[var(--color-success)]/10 border border-[var(--color-success)]/30 px-4 py-3">
          <div className="flex items-center gap-2">
            <span className="text-sm font-semibold text-[var(--color-text)]">
              {t('FULL_ACCESS.TITLE')}
            </span>
            {grantsAll && (
              <code className="text-xs px-1.5 py-0.5 rounded bg-[var(--color-surface)] text-[var(--color-text-secondary)]">
                {'*:*'}
              </code>
            )}
            {grantsPlatform && (
              <code className="text-xs px-1.5 py-0.5 rounded bg-[var(--color-surface)] text-[var(--color-text-secondary)]">
                {'platform.*:*'}
              </code>
            )}
          </div>
          <p className="text-sm text-[var(--color-text-secondary)] mt-1">
            {t('FULL_ACCESS.BODY')}
            {grantsPlatform ? ` ${t('FULL_ACCESS.PLATFORM')}` : ''}
          </p>
        </div>
      )}

      {/* Main content: 70/30 layout */}
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_320px] gap-6">
        {/* Matrix */}
        <div className="min-w-0">
          <PermissionMatrix
            permissions={matrix.permissions}
            onToggle={matrix.toggle}
            onToggleRow={matrix.toggleRow}
            onToggleColumn={matrix.toggleColumn}
            onToggleGroup={matrix.toggleGroup}
            isApplicable={matrix.isApplicable}
            readOnly={readOnly}
          />
        </div>

        {/* Sidebar */}
        <div className="space-y-4">
          <UserAssignmentPanel
            permissionSetId={permissionSetId}
            isPlatformGranting={isPlatformGranting}
            readOnly={readOnly}
          />
          <TeamAssignmentPanel permissionSetId={permissionSetId} readOnly={readOnly} />
          <EffectivePermissionsPanel permissionSetId={permissionSetId} />
        </div>
      </div>

      {/* Unsaved changes dialog */}
      <Dialog isOpen={guard.isDialogOpen} onClose={guard.cancelNavigation} size="sm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('PERMISSION_SETS.UNSAVED_TITLE')}
        </h2>
        <p className="mt-2 text-[var(--color-text-secondary)]">
          {t('common:CONFIRMATION.UNSAVED_CHANGES')}
        </p>
        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={guard.cancelNavigation}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="danger" onPress={guard.confirmNavigation}>
            {t('common:ACTIONS.CONFIRM')}
          </Button>
        </div>
      </Dialog>

      {/* Conflict dialog */}
      <Dialog isOpen={conflictOpen} onClose={() => setConflictOpen(false)} size="sm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('PERMISSION_SETS.CONFLICT_TITLE')}
        </h2>
        <p className="mt-2 text-[var(--color-text-secondary)]">
          {t('PERMISSION_SETS.CONFLICT_MESSAGE')}
        </p>
        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={() => setConflictOpen(false)}>
            {t('common:ACTIONS.CLOSE')}
          </Button>
          <Button
            variant="primary"
            onPress={() => {
              setConflictOpen(false);
              window.location.reload();
            }}
          >
            {t('common:ACTIONS.REFRESH')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

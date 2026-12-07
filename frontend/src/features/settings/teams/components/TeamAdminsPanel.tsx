/**
 * TeamAdminsPanel — per-team administration (ABAC grant).
 *
 * Grants/revokes the per-team admin relationship (NOT a role enum): a granted
 * user may administer THIS team only. Grant/revoke are tenant-admin managed
 * (server enforces `require_tenant_admin`); a per-team admin cannot mint more
 * admins. The picker resolves friendly names from the available-users list.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Surface,
  Button,
  Badge,
  Chip,
  Select,
  SelectItem,
} from '@/shared/components/ui/primitives';
import { useTeamPermissions } from '@/authorization';
import { ShieldCheck, Plus, X } from 'lucide-react';
import { useTeamAdmins, useGrantTeamAdmin, useRevokeTeamAdmin, useAvailableUsers } from '../api';

interface TeamAdminsPanelProps {
  teamId: string;
}

export function TeamAdminsPanel({ teamId }: TeamAdminsPanelProps) {
  const { t } = useI18n(['settings', 'common']);
  // Granting/revoking a team admin is a tenant-admin operation (teams:update).
  const { canUpdate } = useTeamPermissions();
  const { data: adminIds } = useTeamAdmins(teamId);
  const { data: availableUsers } = useAvailableUsers();
  const grantAdmin = useGrantTeamAdmin(teamId);
  const revokeAdmin = useRevokeTeamAdmin(teamId);
  const [selectedUserId, setSelectedUserId] = useState('');

  const admins = adminIds ?? [];
  const users = availableUsers ?? [];

  // Resolve a user id to a friendly label (name → email → id).
  const nameFor = (userId: string): string => {
    const u = users.find((x) => x.userId === userId);
    if (!u) return userId;
    const full = [u.givenName, u.familyName].filter(Boolean).join(' ');
    return full || u.email || userId;
  };

  // Offer only users not already an admin, by friendly label.
  const assignable = users.filter((u) => !admins.includes(u.userId));

  const handleAdd = () => {
    const userId = selectedUserId.trim();
    if (!userId || admins.includes(userId)) return;
    grantAdmin.mutate(userId, { onSuccess: () => setSelectedUserId('') });
  };

  return (
    <Surface variant="card">
      <Surface.Header>
        <div className="flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 text-[var(--color-text-secondary)]" />
          <h2 className="text-sm font-medium text-[var(--color-text)]">
            {t('TEAMS.ADMINS_TITLE')}
          </h2>
          <Badge variant="default">{admins.length}</Badge>
        </div>
      </Surface.Header>
      <Surface.Body>
        <p className="text-xs text-[var(--color-text-secondary)] mb-3">{t('TEAMS.ADMINS_HELP')}</p>

        {admins.length === 0 ? (
          <p className="text-sm text-[var(--color-text-secondary)]">{t('TEAMS.ADMINS_EMPTY')}</p>
        ) : (
          <div className="flex flex-wrap gap-2 mb-4">
            {admins.map((userId) => (
              <Chip key={userId} size="sm" className="flex items-center gap-1">
                {nameFor(userId)}
                {canUpdate && (
                  <button
                    type="button"
                    onClick={() => revokeAdmin.mutate(userId)}
                    className="ml-1 text-[var(--color-text-secondary)] hover:text-danger transition-colors"
                    aria-label={`${t('TEAMS.ADMINS_REVOKE')} ${nameFor(userId)}`}
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </Chip>
            ))}
          </div>
        )}

        {canUpdate && (
          <div className="flex items-end gap-2 mt-2">
            <div className="flex-1">
              <Select
                label={t('TEAMS.ADMINS_ADD')}
                items={assignable}
                selectedKey={selectedUserId || null}
                onSelectionChange={(key) => setSelectedUserId(String(key))}
                placeholder={t('TEAMS.ADMINS_SELECT_PLACEHOLDER')}
              >
                {(u) => (
                  <SelectItem id={u.userId}>
                    {[u.givenName, u.familyName].filter(Boolean).join(' ') || u.email}
                  </SelectItem>
                )}
              </Select>
            </div>
            <Button
              variant="ghost"
              size="sm"
              onPress={handleAdd}
              // Icon-only: without a name a screen reader announces nothing.
              aria-label={t('TEAMS.ADMINS_ADD')}
              isDisabled={!selectedUserId.trim()}
              isPending={grantAdmin.isPending}
            >
              <Plus className="w-4 h-4" />
            </Button>
          </div>
        )}
      </Surface.Body>
    </Surface>
  );
}

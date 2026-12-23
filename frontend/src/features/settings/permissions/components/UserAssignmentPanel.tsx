/**
 * UserAssignmentPanel
 *
 * Surface card showing users assigned to a permission set, with a validated
 * user picker (ComboBox backed by the admin users list — NOT a free-text field
 * that could silently accept a non-existent principal) and unassign buttons.
 *
 * Mirrors the backend platform self-escalation guard: when
 * the set is platform-granting, the assign affordance is disabled with a clear
 * "requires platform authority" message, and a `403` from the server is
 * surfaced as that same message rather than a raw error. The mirror is
 * conservative — it never OFFERS an assignment the backend would reject for
 * lacking platform authority.
 */

import { useEffect, useMemo, useState } from 'react';
import {
  Button,
  Surface,
  Spinner,
  ComboBox,
  ComboBoxItem,
  toast,
} from '@/shared/components/ui/primitives';
import { Plus, X, ShieldAlert } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { useAllTenantUsers, useUsers } from '@/features/users/api/usersHooks';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { usePermissionSetUsers, useAssignUser, useUnassignUser } from '../hooks/useUserHooks';

interface UserAssignmentPanelProps {
  permissionSetId: string;
  /**
   * Whether the set grants any `platform.*` capability. When true, assignment
   * is guarded server-side (assigner must hold the scope) — the UI disables the
   * affordance and explains why.
   */
  isPlatformGranting?: boolean;
  readOnly?: boolean;
  /** Called with the user chosen in the picker (or null), before they are assigned. */
  onCandidateChange?: (userId: string | null) => void;
  /**
   * Resolves the set to assign to, just before the assignment. The Assign screen uses it to
   * create a Space's set on its first assignment; `permissionSetId` may be empty until then.
   * A rejection is the caller's to report.
   */
  beforeAssign?: () => Promise<string>;
  /** Shown in place of the picker when the user list could not be read. */
  pickerError?: string;
}

export function UserAssignmentPanel({
  permissionSetId,
  isPlatformGranting = false,
  readOnly,
  onCandidateChange,
  beforeAssign,
  pickerError,
}: UserAssignmentPanelProps) {
  const { t } = useI18n(['permissions', 'common']);
  const [selectedUserId, setSelectedUserId] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [unassigningUser, setUnassigningUser] = useState<string | null>(null);
  useEffect(() => onCandidateChange?.(selectedUserId), [onCandidateChange, selectedUserId]);

  const { data: assignedIds, isLoading } = usePermissionSetUsers(permissionSetId);
  // Candidates are searched server-side: filtering one loaded page of 60 in the
  // browser answered "no match" for anyone past it. Labels for assigned users
  // need every user, so they come from the bounded full list.
  const debouncedQuery = useDebouncedValue(query);
  const { data: usersResponse, isError: usersFailed } = useUsers({
    pageSize: 60,
    q: debouncedQuery,
  });
  const [preparing, setPreparing] = useState(false);
  const { data: allUsersResponse } = useAllTenantUsers();
  const assignUser = useAssignUser();
  const unassignUser = useUnassignUser();

  const allUsers = useMemo(() => usersResponse?.data.items ?? [], [usersResponse]);

  // Label lookup: userId → "Given Family (email)" | email | userId.
  const userLabel = useMemo(() => {
    const map = new Map<string, string>();
    for (const u of [...(allUsersResponse?.data.items ?? []), ...allUsers]) {
      const name = [u.givenName, u.familyName].filter(Boolean).join(' ').trim();
      map.set(u.userId, name ? `${name} (${u.email})` : u.email || u.userId);
    }
    return map;
  }, [allUsers, allUsersResponse]);

  // Candidate users for the picker: those not already assigned, filtered by the
  // typed query. A validated picker — only real users can be chosen.
  const assigned = useMemo(() => new Set(assignedIds ?? []), [assignedIds]);
  const candidates = useMemo(() => {
    const q = query.trim().toLowerCase();
    return allUsers
      .filter((u) => !assigned.has(u.userId))
      .filter((u) => {
        if (!q) return true;
        const hay = `${u.givenName ?? ''} ${u.familyName ?? ''} ${u.email ?? ''}`.toLowerCase();
        return hay.includes(q);
      })
      .slice(0, 25);
  }, [allUsers, assigned, query]);

  const assignTo = (setId: string, userId: string) => {
    assignUser.mutate(
      { permissionSetId: setId, userId },
      {
        onSuccess: () => {
          setSelectedUserId(null);
          setQuery('');
          toast.success(t('USERS.ASSIGN_SUCCESS'));
        },
        onError: (error) => {
          // Mirror the backend guard: a 403 on a platform-granting set means the
          // assigner lacks platform authority — surface the clear message.
          if (ApiError.isApiError(error) && error.status === 403) {
            toast.error(t('USERS.PLATFORM_AUTHORITY_REQUIRED'));
          } else {
            logger.error('[UserAssignmentPanel] Failed to assign user', { error });
            toast.error(t('USERS.ASSIGN_ERROR'));
          }
        },
      }
    );
  };

  const handleAssign = () => {
    if (!selectedUserId) return;
    if (!beforeAssign) return assignTo(permissionSetId, selectedUserId);
    const userId = selectedUserId;
    setPreparing(true);
    beforeAssign()
      .then((setId) => assignTo(setId, userId))
      .catch(() => undefined)
      .finally(() => setPreparing(false));
  };

  const handleUnassign = (userId: string) => {
    setUnassigningUser(userId);
    unassignUser.mutate(
      { permissionSetId, userId },
      {
        onSuccess: () => {
          setUnassigningUser(null);
          toast.success(t('USERS.UNASSIGN_SUCCESS'));
        },
        onError: (error) => {
          setUnassigningUser(null);
          logger.error('[UserAssignmentPanel] Failed to unassign user', { error });
          toast.error(t('USERS.UNASSIGN_ERROR'));
        },
      }
    );
  };

  const assignDisabled = readOnly || isPlatformGranting;

  return (
    <Surface variant="card" className="p-4">
      <h3 className="text-sm font-medium text-[var(--color-text)] mb-3">{t('USERS.TITLE')}</h3>

      {isPlatformGranting && (
        <div className="flex items-start gap-2 mb-3 text-xs text-[var(--color-text-secondary)]">
          <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5 text-warning" />
          <span>{t('USERS.PLATFORM_AUTHORITY_REQUIRED')}</span>
        </div>
      )}

      {!assignDisabled && usersFailed && pickerError && (
        <p role="alert" className="text-sm text-danger mb-3">
          {pickerError}
        </p>
      )}

      {!assignDisabled && (
        <div className="flex items-center gap-2 mb-3">
          <ComboBox
            items={candidates}
            inputValue={query}
            onInputChange={setQuery}
            selectedKey={selectedUserId}
            onSelectionChange={setSelectedUserId}
            placeholder={t('USERS.PICKER_PLACEHOLDER')}
            menuTrigger="focus"
            className="flex-1"
            aria-label={t('USERS.PICKER_PLACEHOLDER')}
          >
            {(user) => <ComboBoxItem id={user.userId}>{userLabel.get(user.userId)}</ComboBoxItem>}
          </ComboBox>
          <Button
            variant="ghost"
            size="sm"
            onPress={handleAssign}
            isDisabled={!selectedUserId}
            isPending={assignUser.isPending || preparing}
            aria-label={t('USERS.ASSIGN')}
          >
            <Plus className="w-4 h-4" />
          </Button>
        </div>
      )}

      {isLoading ? (
        <div className="flex justify-center py-4">
          <Spinner size="sm" />
        </div>
      ) : !assignedIds || assignedIds.length === 0 ? (
        <p className="text-xs text-[var(--color-text-secondary)] py-2">{t('USERS.NO_USERS')}</p>
      ) : (
        <ul className="space-y-2">
          {assignedIds.map((userId) => (
            <li
              key={userId}
              className="flex items-center justify-between py-1.5 px-2 rounded-md hover:bg-[var(--surface-bg-hover)] transition-colors"
            >
              <span className="text-sm text-[var(--color-text)] truncate">
                {userLabel.get(userId) ?? userId}
              </span>
              {!readOnly && (
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => handleUnassign(userId)}
                  isPending={unassignUser.isPending && unassigningUser === userId}
                  aria-label={t('USERS.UNASSIGN', { user: userLabel.get(userId) ?? userId })}
                >
                  <X className="w-3.5 h-3.5 text-danger" />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </Surface>
  );
}

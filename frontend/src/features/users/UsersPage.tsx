/**
 * UsersPage
 *
 * Full user management page at /settings/users.
 * List view with create/delete dialogs and user actions.
 */

import { useState, useCallback } from 'react';
import { motion } from 'framer-motion';
import { UserPlus } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useActiveTenant } from '@/features/config';
import { Button, toast } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PermissionGate } from '@/authorization';
import { PageHeader } from '@/shared/components/layout';
import {
  useCreateUser,
  useDeleteUser,
  useEnableUser,
  useDisableUser,
  useResetUserPassword,
} from './api';
import { UsersList } from './components/UsersList';
import { actionErrorKey } from './utils/actionErrorKey';
import { CreateUserDialog } from './components/CreateUserDialog';
import { DeleteUserDialog } from './components/DeleteUserDialog';
import { UserDetailsDrawer } from './components/UserDetailsDrawer';
import { ResetPasswordDialog } from './components/ResetPasswordDialog';
import { isPendingUser } from './components/users-columns';
import type { CreateUserInput, UserSummary } from './types/users.types';

export function UsersPage() {
  const { t } = useI18n('settings');
  // The users query lives in `UsersList` with the filters that shape it (it is
  // cursor-paged and server-filtered, so the query and the filter state cannot be
  // owned separately). This only tracks what the grid has loaded, for the heading.
  const [listState, setListState] = useState<{ loaded: number; hasMore: boolean }>({
    loaded: 0,
    hasMore: false,
  });

  // Tenant-admin context: new users are created in the admin's OWN (active)
  // tenant — no cross-tenant picker. The tenant selector is reserved for a
  // platform-scope invocation (not this Organization Console page).
  const { data: activeTenant } = useActiveTenant();
  const currentTenantId = activeTenant?.tenantId ?? '';

  const [showCreate, setShowCreate] = useState(false);
  const [deleteUser, setDeleteUser] = useState<UserSummary | null>(null);
  const [detailsUser, setDetailsUser] = useState<UserSummary | null>(null);
  const [togglingUserId, setTogglingUserId] = useState<string | null>(null);
  const [resetUser, setResetUser] = useState<UserSummary | null>(null);

  const createMutation = useCreateUser();
  const deleteMutation = useDeleteUser();
  const enableMutation = useEnableUser();
  const disableMutation = useDisableUser();
  const resetPwMutation = useResetUserPassword();

  const handleCreate = useCallback(
    (input: CreateUserInput) => {
      createMutation.mutate(input, {
        // Without this a refused create (email taken, tenant inactive) just
        // stopped the spinner and left the dialog open with no explanation.
        onError: (error) => toast.error(t(actionErrorKey(error))),
        onSuccess: () => {
          setShowCreate(false);
          // Every other write on this page confirms itself; without this a create
          // closed the dialog in silence and the admin had to find the new row.
          toast.success(t('USERS.USER_CREATED'));
          logger.info('[UsersAdmin] User created', { email: input.email });
        },
      });
    },
    [createMutation, t]
  );

  const handleDelete = useCallback(() => {
    if (!deleteUser) return;
    const userId = deleteUser.userId;
    deleteMutation.mutate(userId, {
      onSuccess: () => {
        setDeleteUser(null);
        toast.success(t('USERS.USER_DELETED'));
        logger.info('[UsersAdmin] User deleted', { userId });
      },
      onError: (error) => toast.error(t(actionErrorKey(error))),
    });
  }, [deleteUser, deleteMutation, t]);

  const handleToggleStatus = useCallback(
    (user: UserSummary) => {
      const mutation = user.enabled ? disableMutation : enableMutation;
      // Per-row pending state: a shared flag disabled the toggle on every row.
      setTogglingUserId(user.userId);
      mutation.mutate(
        { id: user.userId },
        {
          onSuccess: () =>
            toast.success(user.enabled ? t('USERS.USER_DISABLED') : t('USERS.USER_ENABLED')),
          onError: (error) => toast.error(t(actionErrorKey(error))),
          onSettled: () => setTogglingUserId(null),
        }
      );
    },
    [enableMutation, disableMutation, t]
  );

  // Open the confirmation dialog rather than firing the reset from a single
  // click — a reset emails the user and invalidates their current password.
  // Takes the row rather than an id: the list is cursor-paged and no longer holds
  // a local array to look the id up in, and the row action already has the user.
  const handleResetPassword = useCallback((user: UserSummary) => {
    setResetUser(user);
  }, []);

  const confirmResetPassword = useCallback(() => {
    if (!resetUser) return;
    resetPwMutation.mutate(
      { id: resetUser.userId },
      {
        // The endpoint reports which branch it took: a pending user has no
        // password to reset, so it re-issues the invitation instead. Report what
        // actually happened — this used to always claim a password reset, which
        // told the admin the wrong thing about half the time.
        onSuccess: (result) => {
          const resent = result?.invitationResent;
          toast.success(resent ? t('USERS.INVITE_RESENT') : t('USERS.PASSWORD_RESET_SENT'));
          logger.info('[UsersAdmin] Password reset triggered', {
            userId: resetUser.userId,
            invitationResent: Boolean(resent),
          });
          setResetUser(null);
        },
        onError: (error) => toast.error(t(actionErrorKey(error))),
      }
    );
  }, [resetUser, resetPwMutation, t]);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="Users" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={t('USERS.TITLE')}
              description={t('USERS.DESC')}
              count={listState}
              actions={
                // users:create is what POST /users checks; "invite" is checked nowhere.
                <PermissionGate action="create" subject="User">
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => setShowCreate(true)}
                    aria-label={t('USERS.CREATE_USER')}
                    data-onboarding="users-invite"
                  >
                    <UserPlus className="w-4 h-4 mr-1" />
                    {t('USERS.CREATE_USER')}
                  </Button>
                </PermissionGate>
              }
            />

            {/* One surface, one list. The Invitations tab that used to sit beside
                this was a second way to do the same job: "Create User" already
                provisions the account and emails the invitation, so an admin had
                two places to add a person and two vocabularies for the same
                pending state. Re-sending an invitation is now a row action on the
                pending user itself, which is where an admin looks for it. */}
            <UsersList
              onToggleStatus={handleToggleStatus}
              onResetPassword={handleResetPassword}
              onDelete={setDeleteUser}
              onOpenDetails={setDetailsUser}
              togglingUserId={togglingUserId}
              onLoadedChange={setListState}
            />
          </motion.div>

          {/* Dialogs */}
          <CreateUserDialog
            isOpen={showCreate}
            onClose={() => setShowCreate(false)}
            onSubmit={handleCreate}
            isPending={createMutation.isPending}
            tenantId={currentTenantId}
          />

          {deleteUser && (
            <DeleteUserDialog
              isOpen={!!deleteUser}
              onClose={() => setDeleteUser(null)}
              onConfirm={handleDelete}
              isPending={deleteMutation.isPending}
              user={deleteUser}
            />
          )}

          <UserDetailsDrawer user={detailsUser} onClose={() => setDetailsUser(null)} />

          {resetUser && (
            <ResetPasswordDialog
              isOpen={!!resetUser}
              onClose={() => setResetUser(null)}
              onConfirm={confirmResetPassword}
              isPending={resetPwMutation.isPending}
              email={resetUser.email}
              isInvitePending={isPendingUser(resetUser)}
            />
          )}
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

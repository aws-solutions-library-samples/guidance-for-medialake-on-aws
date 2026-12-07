/**
 * Users table — data-grid column definitions.
 *
 * Cell rendering mirrors the previous hand-rolled `UserRow` markup (same
 * avatar initial, chips, and i18n keys).
 *
 * No column declares `meta.sortField`, so in server mode the grid derives every
 * column as unsortable — deliberately. `GET /users` takes `pageSize`/`cursor`
 * plus `q`/`status` and has no sort params, so a sort header here could only
 * reorder the rows already loaded, which reads as "sorted" while silently
 * ignoring every user on a later page.
 *
 * Widths are explicit because the grid uses `table-layout: fixed`: the two text
 * columns (name, email) take flexible shares and the rest are fixed, so status
 * chips and dates don't claim space that the identity columns need.
 */

import { Chip } from '@/shared/components/ui/primitives';

import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { UserSummary } from '../types/users.types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/** Friendly display name: whichever name parts exist, else the email. */
export function userDisplayName(
  user: Pick<UserSummary, 'givenName' | 'familyName' | 'email'>
): string {
  const name = [user.givenName, user.familyName]
    .map((part) => part?.trim())
    .filter(Boolean)
    .join(' ');
  return name || user.email;
}

/** Signed in through an external identity provider; the password lives there. */
export function isFederatedUser(user: Pick<UserSummary, 'userStatus'>): boolean {
  return user.userStatus === 'EXTERNAL_PROVIDER';
}

/**
 * Cognito statuses meaning "provisioned but never signed in".
 *
 * One definition, because two things read it: the Account column's "Pending"
 * chip and the row action that offers "Resend invitation" instead of "Reset
 * password". If those disagreed, a row could show Pending while offering a
 * password reset the backend would answer by re-sending an invitation.
 *
 * Mirrors `PENDING_USER_STATUSES` in the users repository.
 */
const PENDING_USER_STATUSES = new Set(['FORCE_CHANGE_PASSWORD', 'RESET_REQUIRED']);

export function isPendingUser(user: UserSummary): boolean {
  return PENDING_USER_STATUSES.has(user.userStatus);
}

export function buildUserColumns(t: TFn): DataGridColumnDef<UserSummary>[] {
  return [
    {
      id: 'name',
      accessorFn: (user) => userDisplayName(user),
      header: t('USERS.COLUMNS.NAME'),
      // The identity column, so it gets the slack: left-aligned and the larger
      // flexible share, since a full name is the widest thing on the row and the
      // one a reader scans down. Everything else is fixed-width.
      meta: { width: 'minmax(0, 1.6fr)' },
      cell: ({ row }) => {
        const user = row.original;
        const initial = (userDisplayName(user)[0] ?? '?').toUpperCase();
        return (
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-8 h-8 rounded-full bg-primary/20 flex items-center justify-center shrink-0">
              <span className="text-xs font-semibold text-primary">{initial}</span>
            </div>
            <span
              className="font-medium text-[var(--color-text)] truncate"
              // Fixed column widths mean a long name truncates, so the full
              // value has to stay reachable somewhere.
              title={userDisplayName(user)}
            >
              {userDisplayName(user)}
            </span>
          </div>
        );
      },
    },
    {
      id: 'email',
      accessorKey: 'email',
      header: t('USERS.COLUMNS.EMAIL'),
      // Also left-aligned and flexible: an address is text of unpredictable
      // length, and centring it would ragged both edges of the column.
      meta: { width: 'minmax(0, 1.4fr)' },
      cell: ({ row }) => (
        <span
          className="block truncate text-[var(--color-text-secondary)]"
          title={row.original.email}
        >
          {row.original.email}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'enabled',
      header: t('USERS.COLUMNS.STATUS'),
      meta: { align: 'center', width: 120 },
      cell: ({ row }) => (
        <Chip size="sm" variant={row.original.enabled ? 'success' : 'danger'}>
          {row.original.enabled ? t('USERS.STATUS_ENABLED') : t('USERS.STATUS_DISABLED')}
        </Chip>
      ),
    },
    {
      id: 'account',
      accessorKey: 'userStatus',
      header: t('USERS.COLUMNS.ACCOUNT'),
      meta: { align: 'center', width: 140 },
      cell: ({ row }) => {
        const status = row.original.userStatus;
        if (status === 'FORCE_CHANGE_PASSWORD') {
          return (
            <Chip size="sm" variant="warning">
              {t('USERS.STATUS_PENDING')}
            </Chip>
          );
        }
        if (status === 'RESET_REQUIRED') {
          return (
            <Chip size="sm" variant="warning">
              {t('USERS.STATUS_RESET_REQUIRED')}
            </Chip>
          );
        }
        if (status === 'EXTERNAL_PROVIDER') {
          return (
            <Chip size="sm" variant="default">
              {t('USERS.STATUS_SSO')}
            </Chip>
          );
        }
        return <span className="text-[var(--color-text-secondary)]">—</span>;
      },
    },
    {
      id: 'createdAt',
      accessorKey: 'createdAt',
      header: t('USERS.COLUMNS.CREATED'),
      meta: { align: 'center', width: 132 },
      cell: ({ row }) => renderDateCell(row.original.createdAt, 'text-xs'),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('USERS.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null, // RowActions are injected by the grid when provided.
    },
  ];
}

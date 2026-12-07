/**
 * InvitationsPanel
 *
 * People → Invitations: an invite Form (email Input + role Select + Button) that
 * creates a pending invitation (7-day TTL), and a list of invitations where each
 * row shows a status Chip (variant + icon + label — never color-only),
 * relative expiry, and an overflow Menu (Resend / Revoke / Copy link).
 *
 * Direct-add of an existing user coexists elsewhere (the members surface); this
 * is the invite-by-email path. Server-authorized via the member
 * dual-path (a tenant admin manages only their own tenant).
 */

import { useState } from 'react';
import { MEMBER_ROLES, type MemberRole } from '@/shared/types/memberRole';
import { CheckCircle2, Clock, MailPlus, MoreVertical, XCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  Button,
  Chip,
  Input,
  Menu,
  MenuItem,
  Select,
  SelectItem,
  Skeleton,
  toast,
} from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { useActiveTenant } from '@/features/config/api/configHooks';
import {
  useCreateInvitation,
  useInvitations,
  useResendInvitation,
  useRevokeInvitation,
  type Invitation,
  type InvitationStatus,
} from '../api/invitationHooks';

type ChipVariant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

const STATUS_META: Record<
  InvitationStatus,
  { variant: ChipVariant; icon: typeof Clock; key: string }
> = {
  pending: { variant: 'warning', icon: Clock, key: 'PENDING' },
  accepted: { variant: 'success', icon: CheckCircle2, key: 'ACCEPTED' },
  expired: { variant: 'default', icon: Clock, key: 'EXPIRED' },
  revoked: { variant: 'danger', icon: XCircle, key: 'REVOKED' },
};

const ROLES = MEMBER_ROLES;

export function InvitationsPanel() {
  const { t } = useI18n(['settings', 'common']);
  const { data: activeTenant } = useActiveTenant();
  const tenantId = activeTenant?.tenantId ?? '';

  const { data: invitations, isLoading } = useInvitations(tenantId);
  const createInvitation = useCreateInvitation(tenantId);
  const resendInvitation = useResendInvitation(tenantId);
  const revokeInvitation = useRevokeInvitation(tenantId);

  const [email, setEmail] = useState('');
  const [role, setRole] = useState<MemberRole>('viewer');

  const handleInvite = async () => {
    const trimmed = email.trim();
    if (!trimmed) return;
    try {
      await createInvitation.mutateAsync({ email: trimmed, role });
      toast.success(t('INVITATIONS.INVITE_SENT', { email: trimmed }));
      setEmail('');
    } catch (err) {
      logger.error('[InvitationsPanel] Invite failed', { error: err });
      toast.error(err instanceof Error ? err.message : t('INVITATIONS.INVITE_ERROR'));
    }
  };

  const handleResend = async (inv: Invitation) => {
    try {
      await resendInvitation.mutateAsync(inv.email);
      toast.success(t('INVITATIONS.RESENT', { email: inv.email }));
    } catch (err) {
      logger.error('[InvitationsPanel] Resend failed', { error: err });
    }
  };

  const handleRevoke = async (inv: Invitation) => {
    try {
      await revokeInvitation.mutateAsync(inv.email);
      toast.success(t('INVITATIONS.REVOKED', { email: inv.email }));
    } catch (err) {
      logger.error('[InvitationsPanel] Revoke failed', { error: err });
    }
  };

  const handleCopyLink = async (inv: Invitation) => {
    // The accept link resolves the invite by token server-side; the token isn't
    // returned to the list for security, so we copy a stable accept URL keyed by
    // email + tenant that the admin can share (the invitee's token is emailed).
    const url = `${window.location.origin}/invitations/accept?tenant=${inv.tenantId}&email=${encodeURIComponent(inv.email)}`;
    try {
      await navigator.clipboard.writeText(url);
      toast.success(t('INVITATIONS.LINK_COPIED'));
    } catch {
      toast.error(t('INVITATIONS.COPY_ERROR'));
    }
  };

  const roleLabel = (r: string) => t(`TENANTS.ROLE_${r.toUpperCase()}` as string);

  return (
    <div className="space-y-6">
      {/* Invite form */}
      <div className={`${surfaceClasses('card')} p-4`}>
        <div className="flex items-center gap-2 mb-3">
          <MailPlus className="w-5 h-5 text-primary" aria-hidden="true" />
          <h3 className="text-base font-semibold text-text">{t('INVITATIONS.INVITE_TITLE')}</h3>
        </div>
        <div className="flex flex-col sm:flex-row gap-2 sm:items-end">
          <div className="flex-1">
            <Input
              type="email"
              label={t('INVITATIONS.EMAIL_LABEL')}
              placeholder={t('INVITATIONS.EMAIL_PLACEHOLDER')}
              value={email}
              onChange={setEmail}
            />
          </div>
          <Select
            label={t('INVITATIONS.ROLE_LABEL')}
            items={ROLES.map((r) => ({ id: r }))}
            selectedKey={role}
            onSelectionChange={(k) => setRole(k as MemberRole)}
          >
            {(item: { id: string }) => <SelectItem id={item.id}>{roleLabel(item.id)}</SelectItem>}
          </Select>
          <Button
            variant="primary"
            onPress={handleInvite}
            isDisabled={!email.trim() || createInvitation.isPending}
          >
            {t('INVITATIONS.SEND_INVITE')}
          </Button>
        </div>
      </div>

      {/* Invitation list */}
      <div className={`${surfaceClasses('card')} p-4`}>
        <h3 className="text-base font-semibold text-text mb-3">{t('INVITATIONS.LIST_TITLE')}</h3>
        {isLoading ? (
          <div className="space-y-2">
            <Skeleton className="w-full h-10 rounded-lg" />
            <Skeleton className="w-full h-10 rounded-lg" />
          </div>
        ) : !invitations || invitations.length === 0 ? (
          <p className="text-sm text-text-secondary">{t('INVITATIONS.EMPTY')}</p>
        ) : (
          <ul className="divide-y divide-border">
            {invitations.map((inv) => {
              const meta = STATUS_META[inv.status] ?? STATUS_META.pending;
              const StatusIcon = meta.icon;
              return (
                <li key={inv.email} className="flex items-center gap-3 py-2">
                  <span className="flex-1 min-w-0 truncate text-sm text-text">{inv.email}</span>
                  <Chip variant="soft">{roleLabel(inv.role)}</Chip>
                  <Chip variant={meta.variant} className="flex items-center gap-1">
                    <StatusIcon className="w-3 h-3" aria-hidden="true" />
                    {t(`INVITATIONS.STATUS_${meta.key}`)}
                  </Chip>
                  <Menu
                    aria-label={t('INVITATIONS.ROW_ACTIONS')}
                    onAction={(key) => {
                      if (key === 'resend') void handleResend(inv);
                      else if (key === 'revoke') void handleRevoke(inv);
                      else if (key === 'copy') void handleCopyLink(inv);
                    }}
                    menuChildren={[
                      <MenuItem key="resend" id="resend">
                        {t('INVITATIONS.RESEND')}
                      </MenuItem>,
                      <MenuItem key="copy" id="copy">
                        {t('INVITATIONS.COPY_LINK')}
                      </MenuItem>,
                      <MenuItem key="revoke" id="revoke" variant="danger">
                        {t('INVITATIONS.REVOKE')}
                      </MenuItem>,
                    ]}
                  >
                    <Button variant="ghost" size="icon" aria-label={t('INVITATIONS.ROW_ACTIONS')}>
                      <MoreVertical className="w-4 h-4" aria-hidden="true" />
                    </Button>
                  </Menu>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}

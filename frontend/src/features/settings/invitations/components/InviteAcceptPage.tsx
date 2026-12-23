/**
 * InviteAcceptPage
 *
 * Landing surface for an invite link (`/invitations/accept?token=…`). Accepts
 * the invitation for the signed-in user (JIT membership, server-side) and shows
 * the matching branch for expired / already-accepted / wrong-account / invalid
 * with recovery guidance. On success it routes into the newly-joined tenant.
 */

import { useEffect, useRef, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { CheckCircle2, Clock, XCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Spinner, Surface } from '@/config/design-system';
import { ApiError } from '@/shared/api';
import { useAcceptInvitation } from '../api/invitationHooks';

type Branch =
  | 'accepting'
  | 'success'
  | 'expired'
  | 'already'
  | 'revoked'
  | 'invalid'
  | 'wrong-account'
  | 'error';

function branchFromError(err: unknown): Branch {
  if (ApiError.isApiError(err)) {
    // These are invitation-specific server codes not in the shared ApiErrorCode
    // union, so match on the raw string.
    switch (String(err.code)) {
      case 'INVITATION_EXPIRED':
        return 'expired';
      case 'ALREADY_ACCEPTED':
        return 'already';
      case 'INVITATION_REVOKED':
        return 'revoked';
      case 'INVITATION_NOT_FOUND':
        return 'invalid';
      case 'INVITATION_WRONG_ACCOUNT':
        return 'wrong-account';
      default:
        return 'error';
    }
  }
  return 'error';
}

export function InviteAcceptPage() {
  const { t } = useI18n(['settings', 'common']);
  const navigate = useNavigate();
  const acceptInvitation = useAcceptInvitation();
  const [token] = useState(() => new URLSearchParams(window.location.search).get('token'));
  // No token in the link: nothing to accept.
  const [branch, setBranch] = useState<Branch>(token ? 'accepting' : 'invalid');
  const attempted = useRef(false);

  useEffect(() => {
    if (attempted.current) return;
    attempted.current = true;

    if (!token) return;
    acceptInvitation
      .mutateAsync(token)
      .then(() => setBranch('success'))
      .catch((err) => {
        logger.error('[InviteAcceptPage] Accept failed', { error: err });
        setBranch(branchFromError(err));
      });
    // Run once on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const messageKey: Record<
    Exclude<Branch, 'accepting'>,
    { icon: typeof CheckCircle2; key: string }
  > = {
    success: { icon: CheckCircle2, key: 'SUCCESS' },
    expired: { icon: Clock, key: 'EXPIRED' },
    already: { icon: CheckCircle2, key: 'ALREADY' },
    revoked: { icon: XCircle, key: 'REVOKED' },
    invalid: { icon: XCircle, key: 'INVALID' },
    'wrong-account': { icon: XCircle, key: 'WRONG_ACCOUNT' },
    error: { icon: XCircle, key: 'ERROR' },
  };

  if (branch === 'accepting') {
    return (
      <div className="fixed inset-0 flex items-center justify-center bg-overlay-backdrop">
        <span className="flex items-center gap-2 text-text-secondary">
          <Spinner size="md" aria-hidden="true" />
          {t('INVITATIONS.ACCEPTING')}
        </span>
      </div>
    );
  }

  const meta = messageKey[branch];
  const Icon = meta.icon;

  return (
    <div className="fixed inset-0 flex items-center justify-center p-6 bg-overlay-backdrop">
      <Surface className="max-w-md w-full p-8 text-center space-y-5">
        <div className="flex justify-center">
          <span className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-primary/10">
            <Icon className="w-7 h-7 text-primary" aria-hidden="true" />
          </span>
        </div>
        <h1 className="text-xl font-semibold text-text">
          {t(`INVITATIONS.ACCEPT_${meta.key}_TITLE`)}
        </h1>
        <p className="text-sm text-text-secondary">{t(`INVITATIONS.ACCEPT_${meta.key}_BODY`)}</p>
        <div className="flex flex-col gap-2 pt-2">
          {branch === 'success' ? (
            <Button variant="primary" onPress={() => navigate({ to: '/' })}>
              {t('INVITATIONS.GO_TO_WORKSPACE')}
            </Button>
          ) : (
            <Button variant="secondary" onPress={() => navigate({ to: '/' })}>
              {t('INVITATIONS.GO_HOME')}
            </Button>
          )}
        </div>
      </Surface>
    </div>
  );
}

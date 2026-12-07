/**
 * Delegation Console.
 *
 * Platform-admin surface to view + set per-capability delegation posture:
 *   - capabilities grouped by default posture;
 *   - each with a Select (delegated / reserved) and, for feature toggles, a
 *     forced-value Switch;
 *   - posture shown as a Chip variant + icon + label (never color-only);
 *   - a wide-impact change asks for a blast-radius confirmation Dialog.
 *
 * Consumes the delegation backend via delegationHooks. Gated by <RequirePermission
 * action="manage" subject="Platform"> at the route (affordance mirror).
 */

import { useMemo, useState } from 'react';
import { Lock, ShieldCheck, Users } from 'lucide-react';
import {
  Badge,
  Button,
  Chip,
  Dialog,
  Select,
  SelectItem,
  Spinner,
  Switch,
} from '@/config/design-system';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useApiError } from '@/shared/api';
import { type DelegationPosture, useDelegation, useSetDelegation } from '../api/delegationHooks';

interface DelegationConsoleProps {
  tenantId: string;
}

// Feature toggles are the only capability family that supports 'forced'.
const FORCEABLE = new Set<string>(['features']);

function postureChip(posture: DelegationPosture, t: (k: string) => string) {
  // Variant + icon + text — never color-only.
  if (posture === 'reserved') {
    return (
      <Chip variant="warning">
        <Lock className="w-3 h-3" aria-hidden="true" />
        {t('DELEGATION.POSTURE_RESERVED')}
      </Chip>
    );
  }
  if (posture === 'forced') {
    return (
      <Chip variant="danger">
        <ShieldCheck className="w-3 h-3" aria-hidden="true" />
        {t('DELEGATION.POSTURE_FORCED')}
      </Chip>
    );
  }
  return (
    <Chip variant="success">
      <Users className="w-3 h-3" aria-hidden="true" />
      {t('DELEGATION.POSTURE_DELEGATED')}
    </Chip>
  );
}

export function DelegationConsole({ tenantId }: DelegationConsoleProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: controls, isLoading } = useDelegation(tenantId);
  const setDelegation = useSetDelegation(tenantId);
  const { handleError } = useApiError({ showToast: true });

  // Pending change awaiting blast-radius confirmation.
  const [pending, setPending] = useState<{
    capability: string;
    posture: DelegationPosture;
    forcedValue?: boolean | null;
  } | null>(null);

  // Explicit overrides first, then defaults — a scannable order for the admin.
  const ordered = useMemo(() => {
    const list = controls ?? [];
    return [...list].sort((a, b) => {
      if (a.source !== b.source) return a.source === 'override' ? -1 : 1;
      return a.capability.localeCompare(b.capability);
    });
  }, [controls]);

  if (isLoading) {
    return (
      <div className="flex justify-center p-8">
        <Spinner />
      </div>
    );
  }

  const apply = (capability: string, posture: DelegationPosture, forcedValue?: boolean | null) => {
    setDelegation.mutate(
      { tenantId, capability, posture, forcedValue },
      {
        onError: handleError,
        onSuccess: () =>
          logger.info('[DelegationConsole] posture updated', { capability, posture }),
      }
    );
    setPending(null);
  };

  const requestChange = (
    capability: string,
    posture: DelegationPosture,
    forcedValue?: boolean | null
  ) => {
    // Reserving/forcing a previously-delegated capability is a wide-impact change
    // (locks it for every tenant admin) → confirm first.
    if (posture === 'reserved' || posture === 'forced') {
      setPending({ capability, posture, forcedValue });
      return;
    }
    apply(capability, posture, forcedValue);
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold text-text">{t('DELEGATION.TITLE')}</h1>
        <p className="text-sm text-text-secondary">{t('DELEGATION.SUBTITLE')}</p>
      </div>

      <ul
        className="space-y-2"
        aria-label={t('DELEGATION.TITLE')}
        data-onboarding="platform-delegation-list"
      >
        {ordered.map((c) => (
          <li
            key={c.capability}
            className="flex items-center justify-between gap-4 rounded-lg border border-border bg-surface p-3"
          >
            <div className="flex items-center gap-3">
              <span className="text-sm font-medium text-text">
                {t(`DELEGATION.CAP_${c.capability.toUpperCase()}` as string)}
              </span>
              {postureChip(c.posture, t)}
              {c.source === 'default' && (
                <Badge variant="default">{t('DELEGATION.SOURCE_DEFAULT')}</Badge>
              )}
            </div>

            <div className="flex items-center gap-3">
              {FORCEABLE.has(c.capability) && (
                <Switch
                  isSelected={c.posture === 'forced' && c.forcedValue === true}
                  onChange={(on: boolean) =>
                    requestChange(c.capability, on ? 'forced' : 'delegated', on ? true : null)
                  }
                >
                  <span className="text-xs text-text-secondary">
                    {t('DELEGATION.FORCE_TOGGLE')}
                  </span>
                </Switch>
              )}
              <Select
                aria-label={t('DELEGATION.SET_POSTURE')}
                selectedKey={c.posture === 'forced' ? 'reserved' : c.posture}
                onSelectionChange={(key) =>
                  requestChange(c.capability, String(key) as DelegationPosture)
                }
                items={[
                  { id: 'delegated', label: t('DELEGATION.POSTURE_DELEGATED') },
                  { id: 'reserved', label: t('DELEGATION.POSTURE_RESERVED') },
                ]}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
            </div>
          </li>
        ))}
      </ul>

      {/* Blast-radius confirmation. */}
      <Dialog isOpen={pending !== null} onClose={() => setPending(null)} size="sm">
        <h2 className="text-lg font-semibold text-text">{t('DELEGATION.CONFIRM_TITLE')}</h2>
        <p className="mt-2 text-sm text-text-secondary">{t('DELEGATION.CONFIRM_BODY')}</p>
        <div className="flex justify-end gap-2 pt-6">
          <Button variant="ghost" onPress={() => setPending(null)}>
            {t('common:COMMON.ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isPending={setDelegation.isPending}
            onPress={() =>
              pending && apply(pending.capability, pending.posture, pending.forcedValue)
            }
          >
            {t('DELEGATION.CONFIRM_APPLY')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

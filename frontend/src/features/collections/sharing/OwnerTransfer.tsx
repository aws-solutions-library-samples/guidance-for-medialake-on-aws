/**
 * OwnerTransfer: who owns the collection, and handing it over.
 *
 * Ownership is not a grant: sharing never confers it. It moves only by transfer, which the
 * owner, the owning team's admin and a tenant admin may do (`myPermission.canDelete` is true
 * for exactly that set). A user can hand it to a user or a team; a team's collection goes to a
 * user. A collection with no owner (owned by the tenant, left behind when its owner was
 * removed) is "orphaned", and a tenant admin reassigns it through the admin route. Picking a
 * team needs membership in that team, which the API checks and this control explains.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Select, SelectItem, toast } from '@/shared/components/ui/primitives';
import { useReassignCollection, useTransferOwner } from '../api';
import { PrincipalPicker, type PrincipalSelection } from '../components/PrincipalPicker';
import type { CollectionOwner } from '../types';
import { grantErrorKey } from './levels';

export interface OwnerTransferProps {
  collectionId: string;
  owner: CollectionOwner;
  /** The collection's version, sent so a concurrent change is refused rather than overwritten. */
  version: number | undefined;
  /** The caller may transfer (owner, owning team's admin, tenant admin). */
  canTransfer: boolean;
  /** Display name of the current owner, when known. */
  ownerName: string | undefined;
}

type Target = 'user' | 'team';

export function OwnerTransfer({
  collectionId,
  owner,
  version,
  canTransfer,
  ownerName,
}: OwnerTransferProps) {
  const { t } = useI18n(['collections', 'common']);
  const transfer = useTransferOwner();
  const reassign = useReassignCollection();
  const orphaned = owner.kind === 'tenant';

  const [targetKind, setTargetKind] = useState<Target>('user');
  const [target, setTarget] = useState<PrincipalSelection | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [errorKey, setErrorKey] = useState<string | null>(null);

  const pending = transfer.isPending || reassign.isPending;

  const ownerLabel = orphaned
    ? t('SHARING.OWNER_ORPHANED')
    : t('SHARING.OWNER_IS', {
        kind: t(`SHARING.KIND.${owner.kind.toUpperCase()}`),
        name: ownerName ?? owner.id,
      });

  const run = () => {
    if (!target) return;
    const next = { kind: target.type, id: target.id };
    const callbacks = {
      onSuccess: () => {
        toast.success(t('SHARING.OWNER_DONE', { name: target.label }));
        setTarget(null);
        setConfirming(false);
        setErrorKey(null);
      },
      onError: (error: unknown) => {
        setConfirming(false);
        setErrorKey(grantErrorKey(error));
      },
    };
    if (orphaned) {
      reassign.mutate({ collectionId, data: { owner: next } }, callbacks);
    } else {
      transfer.mutate({ collectionId, data: { owner: next, expectedVersion: version } }, callbacks);
    }
  };

  const typeItems = [
    { id: 'user', label: t('SHARE.PRINCIPAL_USER') },
    { id: 'team', label: t('SHARE.PRINCIPAL_TEAM') },
  ];

  return (
    <section className="space-y-2" aria-label={t('SHARING.OWNER')} data-testid="owner-transfer">
      <h3 className="text-sm font-medium text-[var(--color-text)]">{t('SHARING.OWNER')}</h3>
      <p className="text-sm text-[var(--color-text-secondary)]" data-testid="owner-current">
        {ownerLabel}
      </p>

      {!canTransfer ? (
        <p className="text-xs text-[var(--color-text-secondary)]" data-testid="owner-no-access">
          {orphaned ? t('SHARING.OWNER_ORPHANED_ADMIN_ONLY') : t('SHARING.OWNER_ONLY')}
        </p>
      ) : (
        <div className="space-y-3 rounded-md border border-[var(--color-border)] p-3">
          <p className="text-xs text-[var(--color-text-secondary)]">
            {orphaned ? t('SHARING.REASSIGN_HINT') : t('SHARING.TRANSFER_HINT')}
          </p>
          <Select
            label={t('SHARING.TRANSFER_TO')}
            selectedKey={targetKind}
            onSelectionChange={(key) => {
              if (!key) return;
              setTargetKind(key as Target);
              setTarget(null);
              setConfirming(false);
            }}
            items={typeItems}
            data-testid="owner-target-kind"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <PrincipalPicker
            principalType={targetKind}
            value={target?.id ?? ''}
            onChange={(selection) => {
              setTarget(selection);
              setConfirming(false);
            }}
            excludeIds={owner.kind === targetKind ? [owner.id] : []}
          />
          {targetKind === 'team' && (
            <p className="text-xs text-[var(--color-text-secondary)]">
              {t('SHARING.TRANSFER_TEAM_NOTE')}
            </p>
          )}

          {confirming && target ? (
            <div role="alert" className="space-y-2 text-sm" data-testid="owner-confirm">
              <p className="text-[var(--color-text)]">
                {orphaned
                  ? t('SHARING.REASSIGN_CONFIRM', { name: target.label })
                  : t('SHARING.TRANSFER_CONFIRM', { name: target.label })}
              </p>
              <div className="flex justify-end gap-2">
                <Button variant="ghost" size="sm" onPress={() => setConfirming(false)}>
                  {t('common:ACTIONS.CANCEL')}
                </Button>
                <Button
                  variant="danger"
                  size="sm"
                  onPress={run}
                  isPending={pending}
                  data-testid="owner-confirm-yes"
                >
                  {orphaned ? t('SHARING.REASSIGN') : t('SHARING.TRANSFER')}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex justify-end">
              <Button
                variant="secondary"
                size="sm"
                onPress={() => setConfirming(true)}
                isDisabled={!target || pending}
                data-testid="owner-transfer-start"
              >
                {orphaned ? t('SHARING.REASSIGN') : t('SHARING.TRANSFER')}
              </Button>
            </div>
          )}
          {errorKey && (
            <p
              role="alert"
              className="text-xs text-[var(--color-danger)]"
              data-testid="owner-error"
            >
              {t(errorKey)}
            </p>
          )}
        </div>
      )}
    </section>
  );
}

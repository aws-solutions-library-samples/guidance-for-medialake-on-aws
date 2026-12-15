/**
 * ShareCollectionDialog: who can reach this collection, and at what level.
 *
 * `GET collections/{id}/grants` is people access: users, teams and the whole tenant, each with
 * a level (viewer, contributor, editor, admin). The dialog shows the collection's own grants,
 * the rows inherited from ancestors (read only here, linked to the collection that holds
 * them), the "Everyone in this tenant" row, the switch that stops inheriting, and the owner
 * with its transfer control. Sharing never confers delete or ownership at any level, and the
 * dialog says so. A collection holds at most 100 grants; the count and the limit are shown.
 */

import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Spinner, Switch, toast } from '@/shared/components/ui/primitives';
import {
  useCollection,
  useCollectionGrants,
  usePutGrant,
  useRemoveGrant,
  useSetInheritance,
  useShareablePrincipals,
} from '../api';
import type { GrantLevel, GrantRow } from '../types';
import { AddGrantForm, type AddGrantInput } from './AddGrantForm';
import { GrantRows } from './GrantRows';
import { OwnerTransfer } from './OwnerTransfer';
import { TenantGrantRow } from './TenantGrantRow';
import {
  GRANTS_NEAR_LIMIT,
  MAX_GRANTS,
  grantErrorKey,
  grantableLevels,
  tenantWideLevels,
} from './levels';

export interface ShareCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
}

export function ShareCollectionDialog({
  isOpen,
  onClose,
  collectionId,
  collectionName,
}: ShareCollectionDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const active = isOpen ? collectionId : null;
  const { data: listing, isLoading, isError } = useCollectionGrants(active);
  const { data: collection } = useCollection(active ?? undefined);
  const { data: principals } = useShareablePrincipals({ enabled: isOpen });
  const putGrant = usePutGrant();
  const removeGrant = useRemoveGrant();
  const setInheritance = useSetInheritance();
  const [errorKey, setErrorKey] = useState<string | null>(null);

  const myLevel = collection?.myPermission?.level;
  const levels = useMemo(() => grantableLevels(myLevel), [myLevel]);
  const tenantLevels = useMemo(() => tenantWideLevels(myLevel), [myLevel]);

  const users = useMemo(
    () => new Map((principals?.users ?? []).map((u) => [u.id, u.name])),
    [principals]
  );
  const teams = useMemo(
    () => new Map((principals?.teams ?? []).map((tm) => [tm.id, tm.name])),
    [principals]
  );
  const nameOf = (row: GrantRow) =>
    row.granteeKind === 'user' ? users.get(row.granteeId) : teams.get(row.granteeId);
  const ownerName = listing
    ? listing.owner.kind === 'user'
      ? users.get(listing.owner.id)
      : listing.owner.kind === 'team'
        ? teams.get(listing.owner.id)
        : undefined
    : undefined;

  const rows = listing?.items ?? [];
  const direct = rows.filter((r) => !r.inherited && r.granteeKind !== 'tenant');
  const inherited = rows.filter((r) => r.inherited);
  const tenantGrant = rows.find((r) => !r.inherited && r.granteeKind === 'tenant');
  const grantCount = listing?.grantCount ?? 0;
  const limit = listing?.limit ?? MAX_GRANTS;
  const isFull = grantCount >= limit;
  const nearLimit = !isFull && grantCount >= Math.min(GRANTS_NEAR_LIMIT, limit - 1);
  // Sharing is the admin level's power (or the owner's, or a tenant admin's), whatever it may grant.
  const canShare =
    levels.length > 0 &&
    (myLevel === 'owner' || myLevel === 'admin' || Boolean(collection?.myPermission?.canDelete));
  const busy = putGrant.isPending || removeGrant.isPending || setInheritance.isPending;

  const fail = (error: unknown) => {
    setErrorKey(grantErrorKey(error));
    toast.error(t(grantErrorKey(error)));
  };

  const put = (
    kind: 'user' | 'team' | 'tenant',
    id: string,
    level: GrantLevel,
    expiresAt: string | null,
    onDone?: () => void
  ) => {
    if (!collectionId) return;
    setErrorKey(null);
    putGrant.mutate(
      { collectionId, granteeKind: kind, granteeId: id, data: { level, expiresAt } },
      {
        onSuccess: () => {
          toast.success(t('SHARE.ADDED'));
          onDone?.();
        },
        onError: fail,
      }
    );
  };

  const remove = (kind: 'user' | 'team' | 'tenant', id: string) => {
    if (!collectionId) return;
    setErrorKey(null);
    removeGrant.mutate(
      { collectionId, granteeKind: kind, granteeId: id },
      { onSuccess: () => toast.success(t('SHARE.REMOVED')), onError: fail }
    );
  };

  const handleAdd = (input: AddGrantInput, reset: () => void) =>
    put(input.granteeKind, input.granteeId, input.level, input.expiresAt, reset);

  const title = collectionName
    ? t('SHARE.TITLE_NAMED', { name: collectionName })
    : t('SHARE.TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>

      {isLoading ? (
        <div className="flex justify-center py-8">
          <Spinner />
        </div>
      ) : isError || !listing ? (
        <p role="alert" className="py-6 text-sm text-[var(--color-danger)]">
          {t('SHARING.LOAD_ERROR')}
        </p>
      ) : (
        <div className="mt-4 space-y-5">
          <p
            className={`text-xs ${isFull ? 'text-[var(--color-danger)]' : 'text-[var(--color-text-secondary)]'}`}
            role={isFull || nearLimit ? 'status' : undefined}
            data-testid="grant-count"
          >
            {t('SHARING.COUNT', { count: grantCount, max: limit })}
            {isFull ? ` ${t('SHARING.LIMIT_REACHED', { max: limit })}` : ''}
            {nearLimit ? ` ${t('SHARING.LIMIT_NEAR', { max: limit })}` : ''}
          </p>

          {canShare ? (
            <>
              <AddGrantForm
                levels={levels}
                excludeIds={direct.map((r) => r.granteeId)}
                isPending={putGrant.isPending}
                isFull={isFull}
                onAdd={handleAdd}
              />
              <TenantGrantRow
                grant={tenantGrant}
                allowed={listing.tenantWideAllowed}
                levels={tenantLevels}
                isBusy={busy || (isFull && !tenantGrant)}
                onChange={(level) =>
                  level
                    ? put('tenant', 'tenant', level, tenantGrant?.expiresAt ?? null)
                    : remove('tenant', 'tenant')
                }
              />
            </>
          ) : (
            <p className="text-sm text-[var(--color-text-secondary)]" data-testid="share-read-only">
              {t('SHARING.READ_ONLY')}
            </p>
          )}

          {errorKey && (
            <p
              role="alert"
              className="text-sm text-[var(--color-danger)]"
              data-testid="share-error"
            >
              {t(errorKey)}
            </p>
          )}

          <section aria-label={t('SHARE.CURRENT')}>
            <h3 className="text-sm font-medium text-[var(--color-text)]">{t('SHARE.CURRENT')}</h3>
            {direct.length === 0 && inherited.length === 0 && !tenantGrant ? (
              <p className="py-4 text-sm text-[var(--color-text-secondary)]">{t('SHARE.NONE')}</p>
            ) : (
              <GrantRows
                rows={[...direct, ...inherited]}
                nameOf={nameOf}
                levels={canShare ? levels : []}
                isBusy={busy}
                onChangeLevel={(row, level) =>
                  put(row.granteeKind, row.granteeId, level, row.expiresAt)
                }
                onRemove={(row) => remove(row.granteeKind, row.granteeId)}
              />
            )}
          </section>

          {collection?.parentId && (
            <div className="space-y-1" data-testid="inheritance">
              <Switch
                isSelected={listing.inherit}
                onChange={(inherit) => {
                  if (!collectionId) return;
                  setErrorKey(null);
                  setInheritance.mutate({ collectionId, inherit }, { onError: fail });
                }}
                isDisabled={busy || !canShare}
                data-testid="inherit-switch"
              >
                {t('SHARING.INHERIT')}
              </Switch>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {listing.inherit ? t('SHARING.INHERIT_ON_HINT') : t('SHARING.INHERIT_OFF_HINT')}
              </p>
            </div>
          )}

          {collectionId && (
            <OwnerTransfer
              collectionId={collectionId}
              owner={listing.owner}
              version={collection?.version}
              canTransfer={Boolean(collection?.myPermission?.canDelete)}
              ownerName={ownerName}
            />
          )}
        </div>
      )}

      <div className="flex justify-end pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}

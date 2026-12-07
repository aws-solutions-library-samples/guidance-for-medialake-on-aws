/**
 * ShareCollectionDialog — who can reach this collection, and at what level.
 *
 * `/members` is **people access**, not media: a user or a team plus a permission
 * level. It is deliberately separate from `/assets`.
 *
 * The permission ladder shown here stops at `admin`, and that is the point:
 * sharing never confers **delete** or **ownership transfer**, no matter the level.
 * Those stay with the owner (or the owning team's Owner/Admin). The dialog states
 * it, because "admin" otherwise reads as "can do anything".
 *
 * An optional expiry is offered because the backend honours it — and treats an
 * unparseable expiry as expired, i.e. fails closed.
 */

import { useState } from 'react';
import { Trash2, UserPlus } from 'lucide-react';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import {
  useAddCollectionMemberShare,
  useCollectionMembers,
  useRemoveCollectionMemberShare,
  type CollectionPermission,
} from '../api';
import { PrincipalPicker, type PrincipalSelection } from './PrincipalPicker';

export interface ShareCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
}

type PrincipalType = 'user' | 'team';

export function ShareCollectionDialog({
  isOpen,
  onClose,
  collectionId,
  collectionName,
}: ShareCollectionDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const { data: members, isLoading } = useCollectionMembers(isOpen ? collectionId : null);
  const addShare = useAddCollectionMemberShare();
  const removeShare = useRemoveCollectionMemberShare();

  const [principalId, setPrincipalId] = useState('');
  // Kept so the member list can show a name even before the server echoes one.
  const [principalLabel, setPrincipalLabel] = useState('');
  const [principalType, setPrincipalType] = useState<PrincipalType>('user');
  const [permission, setPermission] = useState<CollectionPermission>('viewer');
  const [expiresAt, setExpiresAt] = useState('');

  const canSubmit = principalId.trim().length > 0 && !addShare.isPending;

  const handleAdd = () => {
    if (!collectionId || !canSubmit) return;
    addShare.mutate(
      {
        collectionId,
        principalId: principalId.trim(),
        principalType,
        permission,
        // A date input yields YYYY-MM-DD; send an instant so the backend's
        // timestamp parse is unambiguous.
        expiresAt: expiresAt ? new Date(`${expiresAt}T23:59:59Z`).toISOString() : null,
      },
      {
        onSuccess: () => {
          toast.success(t('SHARE.ADDED'));
          setPrincipalId('');
          setPrincipalLabel('');
          setExpiresAt('');
        },
        onError: () => toast.error(t('SHARE.ADD_ERROR')),
      }
    );
  };

  const handleRemove = (id: string) => {
    if (!collectionId) return;
    removeShare.mutate(
      { collectionId, principalId: id },
      {
        onSuccess: () => toast.success(t('SHARE.REMOVED')),
        onError: () => toast.error(t('SHARE.REMOVE_ERROR')),
      }
    );
  };

  const principalTypes = [
    { id: 'user' as const, label: t('SHARE.PRINCIPAL_USER') },
    { id: 'team' as const, label: t('SHARE.PRINCIPAL_TEAM') },
  ];

  // Order matters: least to most capable, so the ladder reads correctly.
  const permissions: { id: CollectionPermission; label: string; hint: string }[] = [
    { id: 'viewer', label: t('SHARE.PERMISSION.VIEWER'), hint: t('SHARE.PERMISSION.VIEWER_HINT') },
    {
      id: 'contributor',
      label: t('SHARE.PERMISSION.CONTRIBUTOR'),
      hint: t('SHARE.PERMISSION.CONTRIBUTOR_HINT'),
    },
    { id: 'editor', label: t('SHARE.PERMISSION.EDITOR'), hint: t('SHARE.PERMISSION.EDITOR_HINT') },
    { id: 'admin', label: t('SHARE.PERMISSION.ADMIN'), hint: t('SHARE.PERMISSION.ADMIN_HINT') },
  ];
  const selectedPermission = permissions.find((p) => p.id === permission);

  // One title for both the visible heading and the dialog's accessible name — see
  // CollectionFormDialog for why a heading inside the dialog does not name it.
  const title = collectionName
    ? t('SHARE.TITLE_NAMED', { name: collectionName })
    : t('SHARE.TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>

      {/* Add a principal */}
      <div className="mt-4 space-y-3 rounded-md border border-[var(--color-border)] p-3">
        <Select
          label={t('SHARE.PRINCIPAL_TYPE')}
          selectedKey={principalType}
          onSelectionChange={(k) => {
            if (!k) return;
            setPrincipalType(k as PrincipalType);
            // A user id is meaningless as a team id; clear rather than carry over.
            setPrincipalId('');
            setPrincipalLabel('');
          }}
          items={principalTypes}
          data-testid="share-principal-type"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        <PrincipalPicker
          principalType={principalType}
          value={principalId}
          onChange={(selection: PrincipalSelection) => {
            setPrincipalId(selection.id);
            setPrincipalLabel(selection.label);
          }}
          excludeIds={(members ?? []).map((m) => m.principalId)}
        />

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <Select
              label={t('SHARE.PERMISSIONS')}
              selectedKey={permission}
              onSelectionChange={(k) => k && setPermission(k as CollectionPermission)}
              items={permissions}
              data-testid="share-permission"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {selectedPermission?.hint}
            </p>
          </div>
          <Input
            label={t('SHARE.EXPIRES')}
            type="date"
            value={expiresAt}
            onChange={setExpiresAt}
            data-testid="share-expires"
          />
        </div>

        {/* The thing "admin" does NOT grant. */}
        <p className="text-xs text-[var(--color-text-secondary)]">{t('SHARE.NEVER_GRANTS')}</p>

        <div className="flex justify-end">
          <Button
            variant="primary"
            size="sm"
            onPress={handleAdd}
            isDisabled={!canSubmit}
            isPending={addShare.isPending}
            data-testid="share-add"
          >
            <UserPlus className="mr-1 h-4 w-4" />
            {t('SHARE.ADD')}
          </Button>
        </div>
      </div>

      {/* Existing members */}
      <div className="mt-4">
        <h3 className="text-sm font-medium text-[var(--color-text)]">{t('SHARE.CURRENT')}</h3>
        {isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : !members || members.length === 0 ? (
          <p className="py-4 text-sm text-[var(--color-text-secondary)]">{t('SHARE.NONE')}</p>
        ) : (
          <ul className="mt-2 divide-y divide-[var(--color-border)]">
            {members.map((m) => (
              <li
                key={m.principalId}
                className="flex items-center justify-between gap-3 py-2"
                data-testid="share-member-row"
              >
                <div className="min-w-0">
                  <p className="truncate text-sm text-[var(--color-text)]">
                    {m.principalId === principalId && principalLabel
                      ? principalLabel
                      : m.principalId}
                  </p>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('SHARE.MEMBER_META', {
                      type: m.principalType,
                      permission: m.permission,
                    })}
                    {m.expiresAt ? ` · ${t('SHARE.EXPIRES_ON', { date: m.expiresAt })}` : ''}
                  </p>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => handleRemove(m.principalId)}
                  isDisabled={removeShare.isPending}
                  aria-label={t('SHARE.REMOVE')}
                  data-testid="share-remove"
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="flex justify-end pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}

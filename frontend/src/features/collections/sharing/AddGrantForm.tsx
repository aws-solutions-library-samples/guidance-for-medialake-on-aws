/**
 * AddGrantForm: share with a person or a team.
 *
 * The principal comes from the people picker (`GET collections/shareable-principals`), never a
 * typed id. The level list stops at the caller's own level, and the optional expiry is sent as
 * an instant at the end of the chosen day.
 */

import { useState } from 'react';
import { UserPlus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input, Select, SelectItem } from '@/shared/components/ui/primitives';
import { PrincipalPicker, type PrincipalSelection } from '../components/PrincipalPicker';
import type { GrantLevel } from '../types';

export interface AddGrantInput {
  granteeKind: 'user' | 'team';
  granteeId: string;
  level: GrantLevel;
  expiresAt: string | null;
}

export interface AddGrantFormProps {
  levels: GrantLevel[];
  /** Ids that already have a direct grant, left out of the picker. */
  excludeIds: string[];
  isPending: boolean;
  /** The grant limit is reached: new grants are refused, with the reason shown by the caller. */
  isFull: boolean;
  onAdd: (input: AddGrantInput, reset: () => void) => void;
}

type PrincipalType = 'user' | 'team';

export function AddGrantForm({ levels, excludeIds, isPending, isFull, onAdd }: AddGrantFormProps) {
  const { t } = useI18n(['collections']);
  const [principalType, setPrincipalType] = useState<PrincipalType>('user');
  const [principalId, setPrincipalId] = useState('');
  const [level, setLevel] = useState<GrantLevel>('viewer');
  const [expiresAt, setExpiresAt] = useState('');

  const reset = () => {
    setPrincipalId('');
    setExpiresAt('');
  };

  const selected = levels.includes(level) ? level : (levels[0] ?? 'viewer');
  const canSubmit = principalId.length > 0 && !isPending && !isFull && levels.length > 0;

  const typeItems = [
    { id: 'user', label: t('SHARE.PRINCIPAL_USER') },
    { id: 'team', label: t('SHARE.PRINCIPAL_TEAM') },
  ];
  const levelItems = levels.map((l) => ({
    id: l,
    label: t(`SHARE.PERMISSION.${l.toUpperCase()}`),
  }));

  return (
    <div
      className="space-y-3 rounded-md border border-[var(--color-border)] p-3"
      data-testid="add-grant-form"
    >
      <Select
        label={t('SHARE.PRINCIPAL_TYPE')}
        selectedKey={principalType}
        onSelectionChange={(key) => {
          if (!key) return;
          setPrincipalType(key as PrincipalType);
          setPrincipalId('');
        }}
        items={typeItems}
        data-testid="share-principal-type"
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>

      <PrincipalPicker
        principalType={principalType}
        value={principalId}
        onChange={(selection: PrincipalSelection) => setPrincipalId(selection.id)}
        excludeIds={excludeIds}
        isDisabled={isFull}
      />

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <Select
            label={t('SHARE.PERMISSIONS')}
            selectedKey={selected}
            onSelectionChange={(key) => key && setLevel(key as GrantLevel)}
            items={levelItems}
            data-testid="share-permission"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
            {t(`SHARE.PERMISSION.${selected.toUpperCase()}_HINT`)}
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

      <p className="text-xs text-[var(--color-text-secondary)]">{t('SHARE.NEVER_GRANTS')}</p>

      <div className="flex justify-end">
        <Button
          variant="primary"
          size="sm"
          onPress={() =>
            onAdd(
              {
                granteeKind: principalType,
                granteeId: principalId,
                level: selected,
                expiresAt: expiresAt ? new Date(`${expiresAt}T23:59:59Z`).toISOString() : null,
              },
              reset
            )
          }
          isDisabled={!canSubmit}
          isPending={isPending}
          data-testid="share-add"
        >
          <UserPlus className="mr-1 h-4 w-4" />
          {t('SHARE.ADD')}
        </Button>
      </div>
    </div>
  );
}

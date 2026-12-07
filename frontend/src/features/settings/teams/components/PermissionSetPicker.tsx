/**
 * PermissionSetPicker
 *
 * Controlled multi-select for permission sets used by the create/edit team
 * dialogs. Offers assignable sets in a dropdown by friendly name — never raw
 * permission-set IDs — with the current selection shown as removable chips.
 * Replaces the legacy comma-separated-ID text input.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Chip, Select, SelectItem, ignoreCleared } from '@/shared/components/ui/primitives';
import { Plus, X } from 'lucide-react';
import { usePermissionSets } from '@/features/settings/permissions/hooks';

interface PermissionSetPickerProps {
  /** Currently selected permission set IDs. */
  value: string[];
  /** Called with the full updated selection on add/remove. */
  onChange: (ids: string[]) => void;
}

export function PermissionSetPicker({ value, onChange }: PermissionSetPickerProps) {
  const { t } = useI18n(['settings']);
  const { data: allSets } = usePermissionSets();
  const [selectedPsId, setSelectedPsId] = useState('');

  // Resolve a permission-set id to its friendly name (chips fall back to the
  // raw id only when the set no longer exists).
  const nameFor = (psId: string): string =>
    allSets?.find((s) => s.permissionSetId === psId)?.name ?? psId;

  // Offer only sets NOT already selected.
  const assignableSets = (allSets ?? []).filter((s) => !value.includes(s.permissionSetId));

  const handleAdd = () => {
    if (!selectedPsId || value.includes(selectedPsId)) return;
    onChange([...value, selectedPsId]);
    setSelectedPsId('');
  };

  const handleRemove = (psId: string) => {
    onChange(value.filter((id) => id !== psId));
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-end gap-2">
        <div className="flex-1">
          <Select
            label={t('TEAMS.PERMISSION_SETS_LABEL')}
            items={assignableSets}
            selectedKey={selectedPsId || null}
            onSelectionChange={ignoreCleared((key) => setSelectedPsId(key))}
            placeholder={t('TEAMS.PERMISSION_SET_SELECT_PLACEHOLDER')}
          >
            {(ps) => <SelectItem id={ps.permissionSetId}>{ps.name}</SelectItem>}
          </Select>
        </div>
        <Button
          variant="ghost"
          size="sm"
          onPress={handleAdd}
          isDisabled={!selectedPsId}
          aria-label={t('TEAMS.PERMISSION_SETS_ADD')}
        >
          <Plus className="w-4 h-4" />
        </Button>
      </div>
      {value.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {value.map((psId) => (
            <Chip key={psId} size="sm" className="flex items-center gap-1">
              {nameFor(psId)}
              <button
                type="button"
                onClick={() => handleRemove(psId)}
                className="ml-1 text-[var(--color-text-secondary)] hover:text-danger transition-colors"
                aria-label={`${t('TEAMS.PERMISSION_SETS_REMOVE')} ${nameFor(psId)}`}
              >
                <X className="w-3 h-3" />
              </button>
            </Chip>
          ))}
        </div>
      )}
    </div>
  );
}

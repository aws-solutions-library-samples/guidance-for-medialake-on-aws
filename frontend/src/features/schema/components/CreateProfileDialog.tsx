/**
 * Create a Profile.
 *
 * The axis binding (`axisId` = `axisValue`) is what SELECTS this profile for an instance, and
 * it cannot be changed afterwards — the update route deliberately omits both fields, because
 * re-pointing the binding would re-point every instance that resolved through it. A different
 * binding is a different profile. The dialog says so rather than offering an edit that will
 * later be refused.
 *
 * Both axis fields are optional: an unbound profile is legitimate (it is selected explicitly
 * rather than by axis), which is why they are not validated as required.
 */

import { useState } from 'react';

import { useI18n } from '@/i18n';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  ignoreCleared,
} from '@/shared/components/ui/primitives';

import type { CreateProfileInput, ProfileAssignment } from '../types';

interface CreateProfileDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateProfileInput) => void;
  isPending: boolean;
}

export function CreateProfileDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
}: CreateProfileDialogProps) {
  const { t } = useI18n(['schema', 'common']);

  const [displayName, setDisplayName] = useState('');
  const [axisId, setAxisId] = useState('');
  const [axisValue, setAxisValue] = useState('');
  const [assignment, setAssignment] = useState<ProfileAssignment>('asserted');

  const isValid = displayName.trim().length > 0;

  const handleClose = () => {
    setDisplayName('');
    setAxisId('');
    setAxisValue('');
    setAssignment('asserted');
    onClose();
  };

  const handleSubmit = () => {
    if (!isValid) return;
    const input: CreateProfileInput = { displayName: displayName.trim(), assignment };
    if (axisId.trim()) input.axisId = axisId.trim();
    if (axisValue.trim()) input.axisValue = axisValue.trim();
    onSubmit(input);
  };

  const assignmentItems = [
    { id: 'asserted', label: t('PROFILES.ASSIGNMENT_ASSERTED') },
    { id: 'derived', label: t('PROFILES.ASSIGNMENT_DERIVED') },
  ];

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('PROFILES.CREATE_TITLE')}>
      <h2 className="text-lg font-semibold text-text">{t('PROFILES.CREATE_TITLE')}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('PROFILES.CREATE_DESC')}</p>

      <div className="mt-4 space-y-4">
        <Input
          label={t('PROFILES.FIELD_DISPLAY_NAME')}
          placeholder={t('PROFILES.FIELD_DISPLAY_NAME_PLACEHOLDER')}
          value={displayName}
          onChange={setDisplayName}
          autoFocus
        />

        <fieldset className="rounded-lg border border-border p-3">
          <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('PROFILES.AXIS_SECTION')}
          </legend>
          <p className="mb-2 text-xs text-text-secondary">{t('PROFILES.AXIS_SECTION_HINT')}</p>
          <div className="grid grid-cols-2 gap-3">
            <Input
              label={t('PROFILES.FIELD_AXIS_ID')}
              placeholder={t('PROFILES.FIELD_AXIS_ID_PLACEHOLDER')}
              value={axisId}
              onChange={setAxisId}
            />
            <Input
              label={t('PROFILES.FIELD_AXIS_VALUE')}
              placeholder={t('PROFILES.FIELD_AXIS_VALUE_PLACEHOLDER')}
              value={axisValue}
              onChange={setAxisValue}
            />
          </div>
        </fieldset>

        <div>
          <Select
            label={t('PROFILES.FIELD_ASSIGNMENT')}
            items={assignmentItems}
            selectedKey={assignment}
            onSelectionChange={ignoreCleared((key) =>
              setAssignment(String(key) as ProfileAssignment)
            )}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="mt-1 text-xs text-text-secondary">
            {assignment === 'derived'
              ? t('PROFILES.FIELD_ASSIGNMENT_DERIVED_HINT')
              : t('PROFILES.FIELD_ASSIGNMENT_ASSERTED_HINT')}
          </p>
        </div>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('COMMON.SAVING') : t('PROFILES.CREATE_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}

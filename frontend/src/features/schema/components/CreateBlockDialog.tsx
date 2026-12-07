/**
 * Create a Block.
 *
 * Two fields carry decisions that cannot be undone, and the dialog says so rather than
 * letting an author discover it later:
 *
 * * **The namespace is the identity** — the generated mapping path, the grant
 *   vocabulary and the query key — so it cannot be renamed afterwards.
 * * **The plane is intrinsic.** A `segment` block additionally carries a granularity policy
 *   that decides which documents exist at all, so it cannot be switched to `asset` later.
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

import type { BlockPlane, CreateBlockInput } from '../types';

interface CreateBlockDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateBlockInput) => void;
  isPending: boolean;
}

/**
 * `segment.of.words` — at least two dot-separated lowercase segments.
 *
 * Validated here as well as server-side so a typo is caught before a round-trip, but the
 * server remains the authority: it also refuses a namespace the platform already owns, which
 * the client cannot know.
 */
const NAMESPACE_PATTERN = /^[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)+$/;

export function CreateBlockDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
}: CreateBlockDialogProps) {
  const { t } = useI18n(['schema', 'common']);

  const [namespace, setNamespace] = useState('');
  const [plane, setPlane] = useState<BlockPlane>('asset');
  const [displayName, setDisplayName] = useState('');
  const [description, setDescription] = useState('');

  const namespaceValid = NAMESPACE_PATTERN.test(namespace.trim());
  const isValid = namespaceValid && displayName.trim().length > 0;
  const showNamespaceError = namespace.trim().length > 0 && !namespaceValid;

  const reset = () => {
    setNamespace('');
    setPlane('asset');
    setDisplayName('');
    setDescription('');
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  const handleSubmit = () => {
    if (!isValid) return;
    const input: CreateBlockInput = {
      namespace: namespace.trim(),
      plane,
      displayName: displayName.trim(),
    };
    if (description.trim()) input.description = description.trim();
    onSubmit(input);
  };

  const planeItems = [
    { id: 'asset', label: t('BLOCKS.PLANE_ASSET') },
    { id: 'segment', label: t('BLOCKS.PLANE_SEGMENT') },
  ];

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('BLOCKS.CREATE_TITLE')}>
      <h2 className="text-lg font-semibold text-text">{t('BLOCKS.CREATE_TITLE')}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('BLOCKS.CREATE_DESC')}</p>

      <div className="mt-4 space-y-4">
        <div>
          <Input
            label={t('BLOCKS.FIELD_NAMESPACE')}
            placeholder={t('BLOCKS.FIELD_NAMESPACE_PLACEHOLDER')}
            value={namespace}
            onChange={setNamespace}
            autoFocus
          />
          <p className="mt-1 text-xs text-text-secondary">{t('BLOCKS.FIELD_NAMESPACE_HINT')}</p>
          {showNamespaceError && (
            <p className="mt-1 text-xs text-danger">{t('BLOCKS.FIELD_NAMESPACE_INVALID')}</p>
          )}
        </div>

        <div>
          <Select
            label={t('BLOCKS.FIELD_PLANE')}
            items={planeItems}
            selectedKey={plane}
            onSelectionChange={ignoreCleared((key) => setPlane(String(key) as BlockPlane))}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="mt-1 text-xs text-text-secondary">
            {plane === 'segment'
              ? t('BLOCKS.FIELD_PLANE_SEGMENT_HINT')
              : t('BLOCKS.FIELD_PLANE_ASSET_HINT')}
          </p>
        </div>

        <Input
          label={t('BLOCKS.FIELD_DISPLAY_NAME')}
          placeholder={t('BLOCKS.FIELD_DISPLAY_NAME_PLACEHOLDER')}
          value={displayName}
          onChange={setDisplayName}
        />

        <Input
          label={t('BLOCKS.FIELD_DESCRIPTION')}
          placeholder={t('BLOCKS.FIELD_DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
        />
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('COMMON.SAVING') : t('BLOCKS.CREATE_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}

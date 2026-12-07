/**
 * CollectionFormDialog — create a collection, or edit an existing one.
 *
 * One component for both because the fields overlap almost entirely and the
 * validation must not drift between them. The difference is what the API accepts:
 * **type and membership are fixed at creation.** `UpdateCollectionParams` has no
 * `membershipType` or `collectionTypeId`, and the service rejects an attempt to
 * change them, so in edit mode those controls are shown disabled with a reason
 * rather than hidden — a user who picked "manual" should be able to see that is
 * what it is, and why it cannot be switched.
 */

import { useState } from 'react';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useCollectionTypes, useCreateCollection, useUpdateCollection } from '../api';
import type { Collection } from '../types';
import { CoverArtPicker } from './CoverArtPicker';
import { MetadataEditor } from './MetadataEditor';
import { pairsFromRecord, recordFromPairs, type MetadataPair } from './metadata-pairs';

/** Max name length the API enforces; mirrored so the user is told before submitting. */
const NAME_MAX = 255;

export type MembershipType = 'manual' | 'dynamic' | 'hybrid';

export interface CollectionFormDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Omit to create. Provide to edit that collection. */
  collection?: Collection | null;
  /** Pre-select a parent when creating from inside another collection. */
  parentCollectionId?: string;
  /** Called with the new collection's id after a successful create. */
  onCreated?: (collectionId: string) => void;
}

/**
 * The form state is reset by REMOUNTING on open rather than by an effect: the
 * initial values come straight from props, so keying the body is both simpler and
 * free of the "set state in an effect" hazard (a render with stale values before
 * the effect runs).
 */
export function CollectionFormDialog(props: CollectionFormDialogProps) {
  const key = `${props.isOpen}-${props.collection?.collectionId ?? 'new'}`;
  return <CollectionFormBody key={key} {...props} />;
}

function CollectionFormBody({
  isOpen,
  onClose,
  collection = null,
  parentCollectionId,
  onCreated,
}: CollectionFormDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const isEdit = collection !== null;

  const createCollection = useCreateCollection();
  const updateCollection = useUpdateCollection();
  const { data: types } = useCollectionTypes();

  // Seeded from props; the keyed remount above is what makes a fresh open clean.
  const [name, setName] = useState(collection?.name ?? '');
  const [description, setDescription] = useState(collection?.description ?? '');
  const [membershipType, setMembershipType] = useState<MembershipType>(
    (collection?.membershipType as MembershipType) ?? 'manual'
  );
  const [collectionTypeId, setCollectionTypeId] = useState<string>(
    collection?.collectionTypeId ?? 'default'
  );
  const [color, setColor] = useState<string | null>(collection?.color ?? null);
  const [tags, setTags] = useState((collection?.tags ?? []).join(', '));
  const [pairs, setPairs] = useState<MetadataPair[]>(pairsFromRecord(collection?.metadata));

  const trimmed = name.trim();
  const isValid = trimmed.length >= 1 && trimmed.length <= NAME_MAX;
  const isPending = createCollection.isPending || updateCollection.isPending;

  const handleSubmit = () => {
    if (!isValid) return;

    if (isEdit && collection) {
      updateCollection.mutate(
        {
          id: collection.collectionId,
          data: {
            name: trimmed,
            description: description.trim() || undefined,
            // Cover art is NOT part of this patch: it is image bytes written by
            // its own route, so the picker below saves immediately rather than
            // waiting for this form. See CoverArtPicker.
            color,
            tags: tags
              .split(',')
              .map((v) => v.trim())
              .filter(Boolean),
            metadata: recordFromPairs(pairs),
          },
        },
        {
          onSuccess: () => {
            toast.success(t('EDIT.SUCCESS'));
            onClose();
          },
          onError: () => toast.error(t('EDIT.ERROR')),
        }
      );
      return;
    }

    createCollection.mutate(
      {
        name: trimmed,
        description: description.trim() || undefined,
        membershipType,
        collectionTypeId,
        parentCollectionId,
        // A cover asset cannot be chosen before the collection has any members,
        // but a colour can.
        ...(color ? { color } : {}),
      },
      {
        onSuccess: (created) => {
          toast.success(t('CREATE.SUCCESS'));
          onCreated?.(created.collectionId);
          onClose();
        },
        onError: () => toast.error(t('CREATE.ERROR')),
      }
    );
  };

  const membershipOptions: { id: MembershipType; label: string; hint: string }[] = [
    { id: 'manual', label: t('CREATE.MANUAL'), hint: t('CREATE.MANUAL_HINT') },
    { id: 'dynamic', label: t('CREATE.SMART'), hint: t('CREATE.SMART_HINT') },
    { id: 'hybrid', label: t('CREATE.HYBRID'), hint: t('CREATE.HYBRID_HINT') },
  ];
  const selectedMembership = membershipOptions.find((o) => o.id === membershipType);

  const typeOptions = (types ?? []).map((ct) => ({
    id: ct.typeId,
    label: ct.name,
  }));

  // One title, used for BOTH the visible heading and the dialog's accessible name. A dialog
  // with neither aria-label nor aria-labelledby is announced with no name and warns on every
  // open; a heading rendered inside it names nothing. Kept as a single binding so the two
  // cannot drift apart.
  //
  // (Written without the literal opening tag on purpose: dialogContract.guard.test.ts scans
  // for that text without skipping comments, so mentioning it here registers as an unnamed
  // dialog in this file.)
  const title = isEdit ? t('EDIT.TITLE') : t('CREATE.TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>

      <div className="mt-4 space-y-4">
        <Input
          label={t('CREATE.NAME')}
          value={name}
          onChange={setName}
          placeholder={t('CREATE.NAME_PLACEHOLDER')}
          maxLength={NAME_MAX}
          autoFocus
          data-testid="collection-name-input"
        />

        <TextArea
          label={t('CREATE.DESCRIPTION')}
          value={description}
          onChange={setDescription}
          placeholder={t('CREATE.DESCRIPTION_PLACEHOLDER')}
          rows={3}
          data-testid="collection-description-input"
        />

        <div>
          <Select
            label={t('CREATE.MEMBERSHIP')}
            selectedKey={membershipType}
            onSelectionChange={(key) => key && setMembershipType(key as MembershipType)}
            items={membershipOptions}
            isDisabled={isEdit}
            data-testid="collection-membership-select"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
            {isEdit ? t('CREATE.MEMBERSHIP_LOCKED') : selectedMembership?.hint}
          </p>
        </div>

        {typeOptions.length > 1 && (
          <div>
            <Select
              label={t('CREATE.TYPE')}
              selectedKey={collectionTypeId}
              onSelectionChange={(key) => key && setCollectionTypeId(key)}
              items={typeOptions}
              isDisabled={isEdit}
              data-testid="collection-type-select"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {isEdit && (
              <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                {t('CREATE.TYPE_LOCKED')}
              </p>
            )}
          </div>
        )}
        {/* Appearance and metadata: real, updatable fields. */}
        <div className="space-y-4 border-t border-border pt-4">
          <CoverArtPicker
            collectionId={collection?.collectionId ?? null}
            collection={collection}
            color={color}
            onChange={(next) => {
              if ('color' in next) setColor(next.color ?? null);
            }}
          />
          {isEdit && (
            <MetadataEditor pairs={pairs} onChange={setPairs} tags={tags} onTagsChange={setTags} />
          )}
        </div>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!isValid || isPending}
          isPending={isPending}
          data-testid="collection-submit"
        >
          {isEdit ? t('common:ACTIONS.SAVE') : t('common:ACTIONS.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}

/**
 * CollectionFormDialog — create a collection, or edit an existing one.
 *
 * One component for both because the fields overlap almost entirely and the
 * validation must not drift between them. The difference is what the API accepts:
 * **the type is fixed at creation** (a later block upgrade has its own route), so in edit
 * mode the control is shown disabled with a reason rather than hidden. An edit sends the
 * collection's `version` as `expectedVersion`.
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
import { ApiError } from '@/shared/api';
import {
  SchemaForm,
  pointerToPath,
  pruneEmpty,
  validateSchemaValue,
  withDefaults,
  type JsonSchema,
} from '@/shared/components/schema-form';
import {
  useCollectionTypes,
  useCollectionTypeSchema,
  useCreateCollection,
  useUpdateCollection,
  useUpgradeCollectionType,
} from '../api';
import type { CollectionSummary } from '../types';
import { CoverPicker } from '../cover';

/** Max name length the API enforces; mirrored so the user is told before submitting. */
const NAME_MAX = 255;

/** The server's metadata failures (`details.errors[].path`) as messages by form path. */
function serverMetadataErrors(error: unknown): Record<string, string> | null {
  if (!(error instanceof ApiError) || String(error.code) !== 'METADATA_VALIDATION_FAILED')
    return null;
  const list = (error.details as { errors?: { path: string; message: string }[] } | undefined)
    ?.errors;
  if (!Array.isArray(list)) return null;
  return Object.fromEntries(list.map((entry) => [pointerToPath(entry.path), entry.message]));
}

export interface CollectionFormDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Omit to create. Provide to edit that collection. */
  collection?: CollectionSummary | null;
  /** Pre-select a parent when creating from inside another collection. */
  parentId?: string;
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
  const key = `${props.isOpen}-${props.collection?.id ?? 'new'}`;
  return <CollectionFormBody key={key} {...props} />;
}

function CollectionFormBody({
  isOpen,
  onClose,
  collection = null,
  parentId,
  onCreated,
}: CollectionFormDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const isEdit = collection !== null;

  const createCollection = useCreateCollection();
  const updateCollection = useUpdateCollection();
  const upgradeType = useUpgradeCollectionType();
  const { data: types } = useCollectionTypes();

  // Seeded from props; the keyed remount above is what makes a fresh open clean.
  const [name, setName] = useState(collection?.name ?? '');
  const [description, setDescription] = useState(collection?.description ?? '');
  const [typeId, setTypeId] = useState<string>(collection?.typeId ?? 'default');
  // Metadata is edited against the block major the collection was written with (a type's
  // current major when creating). `null` until the user edits: the shown value is then the
  // stored metadata with the schema defaults filled in.
  const { data: typeSchema } = useCollectionTypeSchema(
    typeId,
    isEdit ? collection?.blockMajor : undefined
  );
  const schema = (typeSchema?.schema ?? null) as JsonSchema | null;
  const [metadataEdits, setMetadataEdits] = useState<Record<string, unknown> | null>(null);
  const [metadataErrors, setMetadataErrors] = useState<Record<string, string>>({});
  const metadata = schema ? (metadataEdits ?? withDefaults(schema, collection?.metadata)) : {};

  const typeBlockMajor = types?.find((ct) => ct.typeId === typeId)?.block?.major ?? null;
  const upgradeTo =
    isEdit && collection?.blockMajor != null && typeBlockMajor !== null
      ? typeBlockMajor > collection.blockMajor
        ? typeBlockMajor
        : null
      : null;

  const trimmed = name.trim();
  const isValid = trimmed.length >= 1 && trimmed.length <= NAME_MAX;
  const isPending = createCollection.isPending || updateCollection.isPending;

  const handleSubmit = () => {
    if (!isValid) return;

    const payload = schema ? (pruneEmpty(metadata) as Record<string, unknown>) : {};
    if (schema) {
      const problems = validateSchemaValue(schema, payload, t);
      setMetadataErrors(problems);
      if (Object.keys(problems).length > 0) return;
    }
    const onMetadataError = (error: unknown) => {
      const fromServer = serverMetadataErrors(error);
      if (fromServer) setMetadataErrors(fromServer);
    };

    if (isEdit && collection) {
      updateCollection.mutate(
        {
          id: collection.id,
          data: {
            expectedVersion: collection.version,
            name: trimmed,
            description: description.trim(),
            metadata: payload,
          },
        },
        {
          onSuccess: () => {
            toast.success(t('EDIT.SUCCESS'));
            onClose();
          },
          onError: (error) => {
            onMetadataError(error);
            toast.error(t('EDIT.ERROR'));
          },
        }
      );
      return;
    }

    createCollection.mutate(
      {
        name: trimmed,
        description: description.trim() || undefined,
        typeId,
        parentId,
        metadata: schema && Object.keys(payload).length > 0 ? payload : undefined,
      },
      {
        onSuccess: (created) => {
          toast.success(t('CREATE.SUCCESS'));
          onCreated?.(created.id);
          onClose();
        },
        onError: (error) => {
          onMetadataError(error);
          toast.error(t('CREATE.ERROR'));
        },
      }
    );
  };

  const handleUpgrade = () => {
    if (!collection || upgradeTo === null) return;
    upgradeType.mutate(
      { id: collection.id, major: upgradeTo, expectedVersion: collection.version },
      {
        onSuccess: () => {
          toast.success(t('METADATA_FORM.UPGRADE_SUCCESS', { major: upgradeTo }));
          onClose();
        },
        onError: (error) => {
          const fromServer = serverMetadataErrors(error);
          if (fromServer) setMetadataErrors(fromServer);
          toast.error(t('METADATA_FORM.UPGRADE_ERROR'));
        },
      }
    );
  };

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

        {typeOptions.length > 1 && (
          <div>
            <Select
              label={t('CREATE.TYPE')}
              selectedKey={typeId}
              onSelectionChange={(key) => {
                if (!key) return;
                setTypeId(key);
                setMetadataEdits(null);
                setMetadataErrors({});
              }}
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
          <CoverPicker collection={collection} />
          {schema && (
            <section aria-label={t('METADATA_FORM.TITLE')} className="space-y-3">
              <h3 className="text-sm font-medium text-text">{t('METADATA_FORM.TITLE')}</h3>
              {isEdit && collection?.blockMajor != null && (
                <p className="text-xs text-text-secondary" data-testid="metadata-major">
                  {t('METADATA_FORM.VERSION', { major: collection.blockMajor })}
                </p>
              )}
              <SchemaForm
                schema={schema}
                value={metadata}
                onChange={setMetadataEdits}
                errors={metadataErrors}
                isDisabled={isPending}
                idPrefix="collection-metadata"
              />
              {upgradeTo !== null && (
                <div className="space-y-1">
                  <p className="text-xs text-text-secondary">
                    {t('METADATA_FORM.UPGRADE_HINT', { major: upgradeTo })}
                  </p>
                  <Button
                    variant="secondary"
                    size="sm"
                    onPress={handleUpgrade}
                    isDisabled={isPending || upgradeType.isPending}
                    isPending={upgradeType.isPending}
                    data-testid="collection-upgrade-type"
                  >
                    {t('METADATA_FORM.UPGRADE', { major: upgradeTo })}
                  </Button>
                </div>
              )}
            </section>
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

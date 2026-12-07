/**
 * CreateEntityDialog — dialog for creating or editing a canonical entity.
 *
 * Loose V1 form: entity type + name (+ optional comma-separated aliases). When
 * an `entity` is supplied the dialog runs in **edit** mode (prefilled, PATCH via
 * `useUpdateEntity`); otherwise it **creates** (POST via `useCreateEntity`). On
 * success the entity lists are invalidated and (because the list reads
 * DynamoDB) the change appears immediately.
 *
 * ## Location-bearing types
 *
 * When the selected type declares a `geoPoint` field — decided from the
 * capabilities document by declared TYPE, never by the type's name — the create
 * form offers "add a location next". On success the dialog hands off to the
 * same `LocationEditor` the entity page uses, for the entity it just minted, so
 * a location is created with its address and point in one governed write rather
 * than typed into loose create-time metadata (which the seeded schema never
 * validates). Edit mode does not offer it: the entity page's map card owns that.
 */

import { useState } from 'react';
import {
  Checkbox,
  Dialog,
  Button,
  Input,
  Select,
  SelectItem,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useEffectiveCapabilities } from '@/shared/api/capabilities';
import { getMapStyleUrl } from '@/config/awsConfig';
import { useCreateEntity, useUpdateEntity, useEntityTypes } from '../api';
import { LocationEditor } from '../view-renderer/support/LocationEditor';
import { GEO_FIELD_TYPES } from '../view-renderer/support/supportSectionModel';
import type { Entity } from '../types';

export interface CreateEntityDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** When provided, the dialog edits this entity (PATCH) instead of creating. */
  entity?: Entity | null;
}

interface TypeOption {
  id: string;
  label: string;
}

export function CreateEntityDialog({ isOpen, onClose, entity }: CreateEntityDialogProps) {
  const { t } = useI18n(['entities', 'common']);
  const isEdit = Boolean(entity);
  const createEntity = useCreateEntity();
  const updateEntity = useUpdateEntity(entity?.id ?? '');
  // Type dropdown is driven by the entity-type catalog (system + tenant types),
  // so newly authored types are immediately selectable.
  const { data: entityTypes = [] } = useEntityTypes();
  // Only the create form asks whether the type carries a location; the read is
  // cheap (cache-validated) and shared with every other capabilities consumer.
  const { data: capabilities } = useEffectiveCapabilities({ enabled: isOpen && !isEdit });

  // Initial values come from the target entity (edit) or blanks (create). The
  // dialog is mounted fresh each time it opens (call sites render it only while
  // open), so these lazy initializers always reflect the current target.
  const [entityType, setEntityType] = useState<string>(entity?.entityTypeId ?? 'person');
  const [name, setName] = useState(entity?.name ?? '');
  const [aliases, setAliases] = useState((entity?.aliases ?? []).join(', '));
  const [error, setError] = useState<string | null>(null);
  const [addLocation, setAddLocation] = useState(true);
  /** The entity just minted, while its location is being set. */
  const [created, setCreated] = useState<Entity | null>(null);

  const typeOptions: TypeOption[] = entityTypes.map((et) => ({
    id: et.id,
    label: et.displayName,
  }));

  // Capabilities-driven: a type is location-bearing when ANY of
  // its keys is geo-classified, whatever it is called.
  const typeKeys = capabilities?.resolvableTypes?.[entityType]?.keys;
  const isLocationBearing =
    typeKeys !== undefined &&
    Object.values(typeKeys).some(
      (key) => typeof key.type === 'string' && GEO_FIELD_TYPES.has(key.type)
    );

  const handleSubmit = () => {
    setError(null);
    const trimmedName = name.trim();
    if (!trimmedName) {
      return;
    }
    const aliasList = aliases
      .split(',')
      .map((value) => value.trim())
      .filter(Boolean);

    if (isEdit) {
      updateEntity.mutate(
        { entityTypeId: entityType, name: trimmedName, aliases: aliasList },
        {
          onSuccess: () => onClose(),
          onError: () => setError(t('EDIT.ERROR')),
        }
      );
      return;
    }

    createEntity.mutate(
      {
        entityTypeId: entityType,
        name: trimmedName,
        ...(aliasList.length > 0 && { aliases: aliasList }),
      },
      {
        onSuccess: (minted) => {
          if (isLocationBearing && addLocation) {
            // Hand off to the location editor for the entity that now exists.
            setCreated(minted);
            return;
          }
          onClose();
        },
        onError: () => setError(t('CREATE.ERROR')),
      }
    );
  };

  const isPending = isEdit ? updateEntity.isPending : createEntity.isPending;
  const isSubmitDisabled = !name.trim() || isPending;

  if (created !== null) {
    // The entity exists; closing the editor (saved or cancelled) closes the flow.
    return (
      <LocationEditor
        isOpen
        onClose={onClose}
        entityId={created.id}
        initial={{}}
        mapStyleUrl={getMapStyleUrl()}
        sectionId="create"
      />
    );
  }

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <h2 className="text-lg font-semibold text-text">
        {isEdit ? t('EDIT.TITLE') : t('CREATE.TITLE')}
      </h2>

      <div className="mt-4 space-y-4">
        <Select
          label={t('CREATE.TYPE')}
          items={typeOptions}
          selectedKey={entityType}
          onSelectionChange={(key) => setEntityType(String(key))}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        <Input
          label={t('CREATE.NAME')}
          value={name}
          onChange={setName}
          placeholder={t('CREATE.NAME_PLACEHOLDER')}
          isRequired
          autoFocus
        />

        <Input
          label={t('CREATE.ALIASES')}
          value={aliases}
          onChange={setAliases}
          placeholder={t('CREATE.ALIASES_PLACEHOLDER')}
        />

        {!isEdit && isLocationBearing ? (
          <Checkbox
            isSelected={addLocation}
            onChange={setAddLocation}
            data-testid="create-entity-add-location"
          >
            {t('CREATE.ADD_LOCATION')}
          </Checkbox>
        ) : null}

        {error ? (
          <p className="text-sm text-danger" role="alert">
            {error}
          </p>
        ) : null}
      </div>

      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={isSubmitDisabled}>
          {isEdit
            ? t('common:ACTIONS.SAVE')
            : isLocationBearing && addLocation
              ? t('CREATE.CREATE_AND_LOCATE')
              : t('common:ACTIONS.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}

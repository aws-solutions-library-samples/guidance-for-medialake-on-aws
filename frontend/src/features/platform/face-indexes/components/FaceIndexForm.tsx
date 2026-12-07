/**
 * FaceIndexForm — the fields shared by the create and edit dialogs.
 *
 * Owns the entity-type association picker and the searchable toggle. The slug field is
 * create-only (immutable after creation: it is baked into the Rekognition collection
 * id) and lives in `CreateFaceIndexDialog`.
 *
 * Association semantics matter enough to say in the UI: picking a type here sets the
 * DEFAULT DESTINATION for identities of that type that have not yet stored a face. It
 * never moves anything — an identity's home index is fixed on its first attachment.
 */

import { useI18n } from '@/i18n';
import { Checkbox, CheckboxGroup, Input, Switch } from '@/shared/components/ui/primitives';
import { useEntityTypes } from '@/features/entities/api';
import { KIND_BEARING_ENTITY_TYPES, type FaceIndex } from '../types';

export interface FaceIndexFormValues {
  displayName: string;
  associatedEntityTypes: string[];
  searchable: boolean;
}

interface FaceIndexFormProps {
  values: FaceIndexFormValues;
  onChange: (values: FaceIndexFormValues) => void;
  /** Every index the tenant has — to show which types are already routed elsewhere. */
  indexes: FaceIndex[];
  /** The index being edited, so its own routes are not reported as "taken". */
  currentSlug?: string;
  isDisabled?: boolean;
}

export function FaceIndexForm({
  values,
  onChange,
  indexes,
  currentSlug,
  isDisabled,
}: FaceIndexFormProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: entityTypes = [], isLoading: typesLoading } = useEntityTypes();

  // A type is associated with at most one index. A type already routed to another
  // index is still selectable — the backend re-points the route atomically — but the
  // form says where it goes today so the move is deliberate.
  const routedElsewhere = new Map<string, string>();
  for (const index of indexes) {
    if (index.indexSlug === currentSlug) continue;
    for (const type of index.associatedEntityTypes) {
      routedElsewhere.set(type, index.displayName || index.indexSlug);
    }
  }

  const eligibleTypes = entityTypes.filter((type) => !KIND_BEARING_ENTITY_TYPES.has(type.id));

  return (
    <div className="space-y-5">
      <Input
        label={t('FACE_INDEXES.FORM.DISPLAY_NAME')}
        value={values.displayName}
        onChange={(displayName) => onChange({ ...values, displayName })}
        maxLength={80}
        isDisabled={isDisabled}
        isRequired
      />

      <div className="space-y-1.5">
        <CheckboxGroup
          label={t('FACE_INDEXES.FORM.ASSOCIATED_TYPES')}
          aria-label={t('FACE_INDEXES.FORM.ASSOCIATED_TYPES')}
          value={values.associatedEntityTypes}
          onChange={(associatedEntityTypes) => onChange({ ...values, associatedEntityTypes })}
          isDisabled={isDisabled || typesLoading}
        >
          {eligibleTypes.map((type) => {
            const elsewhere = routedElsewhere.get(type.id);
            return (
              <Checkbox key={type.id} value={type.id}>
                <span className="text-sm text-text">{type.displayName}</span>
                {elsewhere ? (
                  <span className="ml-2 text-xs text-text-secondary">
                    {t('FACE_INDEXES.FORM.ROUTED_TO', { name: elsewhere })}
                  </span>
                ) : null}
              </Checkbox>
            );
          })}
        </CheckboxGroup>
        {typesLoading ? (
          <p className="text-xs text-text-secondary">{t('common:STATUS.LOADING')}</p>
        ) : eligibleTypes.length === 0 ? (
          <p className="text-xs text-text-secondary">{t('FACE_INDEXES.FORM.NO_ELIGIBLE_TYPES')}</p>
        ) : null}
        <p className="text-xs text-text-secondary">
          {t('FACE_INDEXES.FORM.ASSOCIATED_TYPES_HELP')}
        </p>
      </div>

      <div className="flex items-start justify-between gap-4 py-1">
        <div className="space-y-0.5">
          <span className="text-sm font-medium text-text">{t('FACE_INDEXES.FORM.SEARCHABLE')}</span>
          <p className="text-xs text-text-secondary">{t('FACE_INDEXES.FORM.SEARCHABLE_HELP')}</p>
        </div>
        <Switch
          isSelected={values.searchable}
          onChange={(searchable) => onChange({ ...values, searchable })}
          isDisabled={isDisabled}
          aria-label={t('FACE_INDEXES.FORM.SEARCHABLE')}
        />
      </div>
    </div>
  );
}

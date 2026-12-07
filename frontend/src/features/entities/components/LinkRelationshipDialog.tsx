/**
 * LinkRelationshipDialog — create a typed entity↔entity relationship.
 *
 * The dialog's entity is the **source**: the user picks a relationship type
 * (from the Schema-owned catalog, narrowed to types whose source endpoint
 * admits this entity's type AND identity kind), then a target entity (narrowed
 * to the type's target endpoints and kind constraints when constrained), and
 * links them. Endpoint / cardinality / self-link / kind rules are enforced
 * server-side; the picker narrowing is just UX.
 *
 * Gated by `entities:link` at the call site (the detail page).
 */

import { useId, useMemo, useState } from 'react';
import { Button, Dialog, Select, SelectItem, Spinner, toast } from '@/config/design-system';
import { useI18n } from '@/i18n';
import type { IdentityKind } from '../types';
import {
  satisfiesEndpointConstraint,
  useCreateRelationship,
  useEntities,
  useRelationshipTypes,
  type RelationshipTypeOption,
} from '../api';

interface LinkRelationshipDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The source entity the new relationship originates from. */
  sourceEntityId: string;
  /** The source entity's type id — used to narrow applicable relationship types. */
  sourceEntityTypeId: string;
  /**
   * The source entity's identity kind, when it has one. Needed because a
   * relationship type may constrain its source endpoint by kind rather than by
   * type — `portrays` requires a `human_person` source, and both endpoints are
   * `person`, so the type alone cannot decide whether this entity may be the
   * source at all.
   */
  sourceIdentityKind?: IdentityKind;
}

export function LinkRelationshipDialog({
  isOpen,
  onClose,
  sourceEntityId,
  sourceEntityTypeId,
  sourceIdentityKind,
}: LinkRelationshipDialogProps) {
  const { t } = useI18n(['entities', 'common']);
  const { data: relationshipTypes = [], isLoading: typesLoading } = useRelationshipTypes();
  const { data: entities = [] } = useEntities();
  const createRelationship = useCreateRelationship(sourceEntityId);
  /*
    The dialog's accessible name. RAC's `Dialog` warns on every open when it finds
    neither a `<Heading slot="title">` nor an aria label, and it shipped with a plain
    `<h2>` — so the dialog had no name at all for a screen reader, on the surface
    now reachable from four relationship sections.

    `aria-labelledby` over `aria-label` so the name IS the visible heading rather
    than a second copy of the same string, and `useId` over a hardcoded id because a
    literal would be a collision waiting for a second dialog. `Heading slot="title"`
    would need a direct `react-aria-components` import, which this repo's frontend
    rules forbid outside the primitives layer.
  */
  const titleId = useId();

  const [relationshipType, setRelationshipType] = useState('');
  const [targetEntityId, setTargetEntityId] = useState('');

  // Only relationship types this entity may actually be the source of: its type
  // must be admitted (empty source_types = unconstrained) AND its identity kind
  // must satisfy any source field constraint. Offering `portrays` on a character
  // would be offering a link that can only 422.
  const applicableTypes = useMemo(
    () =>
      relationshipTypes.filter(
        (rt) =>
          (rt.sourceTypes.length === 0 || rt.sourceTypes.includes(sourceEntityTypeId)) &&
          satisfiesEndpointConstraint(rt, 'source', { identityKind: sourceIdentityKind })
      ),
    [relationshipTypes, sourceEntityTypeId, sourceIdentityKind]
  );

  const selectedType = applicableTypes.find((rt) => rt.id === relationshipType);

  // Target candidates: other entities, narrowed by the selected type's target
  // endpoints when constrained (self is always excluded).
  const targetCandidates = useMemo(
    () =>
      entities.filter((e) => {
        if (e.id === sourceEntityId) return false;
        if (!selectedType) return true;
        if (
          selectedType.targetTypes.length > 0 &&
          !selectedType.targetTypes.includes(e.entityTypeId)
        ) {
          return false;
        }
        return satisfiesEndpointConstraint(selectedType, 'target', e);
      }),
    [entities, sourceEntityId, selectedType]
  );

  const handleClose = () => {
    setRelationshipType('');
    setTargetEntityId('');
    onClose();
  };

  const handleSubmit = () => {
    if (!relationshipType || !targetEntityId) return;
    createRelationship.mutate(
      { relationshipType, targetEntityId },
      {
        onSuccess: () => {
          toast.success(t('LINK.SUCCESS'));
          handleClose();
        },
        onError: () => toast.error(t('LINK.ERROR')),
      }
    );
  };

  const isSubmitDisabled = !relationshipType || !targetEntityId || createRelationship.isPending;

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md" aria-labelledby={titleId}>
      <h2 id={titleId} className="text-lg font-semibold text-text">
        {t('LINK.TITLE')}
      </h2>

      <div className="space-y-4 mt-4">
        {typesLoading ? (
          <div className="flex justify-center py-4">
            <Spinner />
          </div>
        ) : applicableTypes.length === 0 ? (
          <p className="text-sm text-text-secondary">{t('LINK.NO_TYPES')}</p>
        ) : (
          <>
            <Select
              label={t('LINK.TYPE_LABEL')}
              placeholder={t('LINK.TYPE_PLACEHOLDER')}
              items={applicableTypes}
              selectedKey={relationshipType || null}
              onSelectionChange={(key) => {
                setRelationshipType((key as string) ?? '');
                setTargetEntityId('');
              }}
            >
              {(item: RelationshipTypeOption) => (
                <SelectItem id={item.id}>{item.displayName}</SelectItem>
              )}
            </Select>

            {relationshipType ? (
              targetCandidates.length === 0 ? (
                <p className="text-sm text-text-secondary">{t('LINK.NO_TARGETS')}</p>
              ) : (
                <Select
                  label={t('LINK.TARGET_LABEL')}
                  placeholder={t('LINK.TARGET_PLACEHOLDER')}
                  items={targetCandidates}
                  selectedKey={targetEntityId || null}
                  onSelectionChange={(key) => setTargetEntityId((key as string) ?? '')}
                >
                  {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
                </Select>
              )
            ) : null}
          </>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={isSubmitDisabled}>
          {t('LINK.SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}

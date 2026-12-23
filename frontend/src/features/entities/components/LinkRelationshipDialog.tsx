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
 * When a contract declares **endpoint pairs** (`depicts`: `location →
 * narrative-location`, later `person → character`), the target types offered are
 * the pairs' targets for THIS source type, not the raw `targetTypes` union — see
 * `pairedEndpointTypes`. The dialog only ever links FROM the page entity, so the
 * reverse narrowing (`'source'` given a target) is available in the helper and not
 * used here.
 *
 * Once a target is chosen, the contract's editable EDGE fields are offered as inputs
 * (`LinkEdgeFields`) — a depiction's scope and period, a
 * note — and only the values a person set travel as the link's `metadata`. The dialog sends
 * no key the type does not declare (the service refuses one), and shows the service's own
 * message when it refuses a value.
 *
 * Gated by `entities:link` at the call site (the detail page).
 */

import { useId, useMemo, useState } from 'react';
import { Button, Dialog, Select, SelectItem, Spinner, toast } from '@/config/design-system';
import { useI18n } from '@/i18n';
import type { IdentityKind } from '../types';
import {
  editableEdgeFields,
  pairedEndpointTypes,
  satisfiesEndpointConstraint,
  useCreateRelationship,
  useEntities,
  useRelationshipTypes,
  type RelationshipTypeOption,
} from '../api';
import { errorCode } from '../api/lifecycle';
import { LinkEdgeFields } from './LinkEdgeFields';
import { edgeMetadataFromDraft, type EdgeFieldDraft } from './linkEdgeFieldsModel';

/**
 * The Entity Service's refusal of a link whose metadata names a key the relationship type does
 * not declare, or a value its field does not accept. Its message names the key or field and
 * says what the type accepts, so it is shown as written rather than as a generic failure.
 */
const EDGE_METADATA_INVALID = 'ENT_EDGE_METADATA_INVALID';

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
   * type — a tenant contract may require a `human_person` source while both
   * endpoints are `person`, so the type alone cannot decide whether this entity
   * may be the source at all.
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
  const [edgeDraft, setEdgeDraft] = useState<EdgeFieldDraft>({});

  // Only relationship types this entity may actually be the source of: its type
  // must be admitted (empty source_types = unconstrained) AND its identity kind
  // must satisfy any source field constraint. Offering a kind-constrained contract to
  // an entity of the wrong kind would be offering a link that can only 422.
  //
  // A contract that declares ENDPOINT PAIRS also needs a pair that STARTS from this
  // type. The two endpoint lists are a cross product only when no pairs are declared;
  // once they are, `sourceTypes.includes(type)` is necessary but not sufficient — a
  // type listed as a source for one pair has nothing to link to if no pair begins
  // with it, and every submit would be refused with SCHEMA-023.
  const applicableTypes = useMemo(
    () =>
      relationshipTypes.filter((rt) => {
        const pairedTargets = pairedEndpointTypes(rt, 'target', sourceEntityTypeId);
        return (
          (rt.sourceTypes.length === 0 || rt.sourceTypes.includes(sourceEntityTypeId)) &&
          (pairedTargets === null || pairedTargets.length > 0) &&
          satisfiesEndpointConstraint(rt, 'source', { identityKind: sourceIdentityKind })
        );
      }),
    [relationshipTypes, sourceEntityTypeId, sourceIdentityKind]
  );

  const selectedType = applicableTypes.find((rt) => rt.id === relationshipType);

  // Target candidates: other entities, narrowed by the selected type's target
  // endpoints when constrained (self is always excluded). When the type declares
  // endpoint PAIRS, the admissible targets are the pairs' targets for THIS source type
  // rather than the raw `targetTypes` — the raw list is the union across every pair,
  // which is exactly what would offer a location a character on `depicts`.
  const targetCandidates = useMemo(() => {
    const pairedTargets = selectedType
      ? pairedEndpointTypes(selectedType, 'target', sourceEntityTypeId)
      : null;
    return entities.filter((e) => {
      if (e.id === sourceEntityId) return false;
      if (!selectedType) return true;
      if (pairedTargets !== null) {
        if (!pairedTargets.includes(e.entityTypeId)) return false;
      } else if (
        selectedType.targetTypes.length > 0 &&
        !selectedType.targetTypes.includes(e.entityTypeId)
      ) {
        return false;
      }
      return satisfiesEndpointConstraint(selectedType, 'target', e);
    });
  }, [entities, sourceEntityId, sourceEntityTypeId, selectedType]);

  // The edge fields a person may set for THIS pairing: the contract's editable fields,
  // minus what the pair stamps (`depictionType` on `depicts`). Shown once a target is
  // chosen, because the pairing — and so the stamped set — depends on its type.
  const targetTypeId = targetCandidates.find((e) => e.id === targetEntityId)?.entityTypeId ?? null;
  const edgeFields =
    selectedType && targetTypeId
      ? editableEdgeFields(selectedType, sourceEntityTypeId, targetTypeId)
      : [];
  const { metadata, errors: edgeErrors } = edgeMetadataFromDraft(edgeFields, edgeDraft);
  const hasEdgeErrors = Object.keys(edgeErrors).length > 0;

  const handleClose = () => {
    setRelationshipType('');
    setTargetEntityId('');
    setEdgeDraft({});
    onClose();
  };

  const handleSubmit = () => {
    if (!relationshipType || !targetEntityId || hasEdgeErrors) return;
    createRelationship.mutate(
      {
        relationshipType,
        targetEntityId,
        // Only set values travel: a blank input is "not set", never `""`.
        ...(Object.keys(metadata).length > 0 ? { metadata } : {}),
      },
      {
        onSuccess: () => {
          toast.success(t('LINK.SUCCESS'));
          handleClose();
        },
        onError: (error) =>
          toast.error(errorCode(error) === EDGE_METADATA_INVALID ? error.message : t('LINK.ERROR')),
      }
    );
  };

  const isSubmitDisabled =
    !relationshipType || !targetEntityId || hasEdgeErrors || createRelationship.isPending;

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
                setEdgeDraft({});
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

            <LinkEdgeFields
              fields={edgeFields}
              draft={edgeDraft}
              errors={edgeErrors}
              onChange={(name, value) => setEdgeDraft((current) => ({ ...current, [name]: value }))}
            />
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

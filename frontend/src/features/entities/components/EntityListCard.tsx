/**
 * EntityListCard — the shared entity-card renderer for list and search grids.
 *
 * Grid-wide reads happen once in `useEntityListCardRenderer`; the returned
 * function accepts optional surface context for grouped-chip suppression and
 * loaded-result duplicate cues without creating per-type card code.
 */
import { useCallback, useMemo, type ReactNode } from 'react';
import type { PressEvent } from 'react-aria';

import { useI18n } from '@/i18n';
import { useCardConfig } from '@/shared/components/cards/context/CardConfigContext';
import {
  useEntityCardActions,
  type EntityCardSurface,
} from '@/shared/components/cards/actions/useEntityCardActions';
import type { GenericCardAction } from '@/shared/components/cards/types';
import {
  useEntityFieldPreferences,
  useHideEmptyMetadataFields,
} from '@/stores/cardPreferencesStore';

import { useCuedPosterUrl } from '../model/cuedPoster';
import {
  entityCardModel,
  type EntityCardIdentityLabels,
  type EntityCardModel,
} from '../model/entityCard';
import type { Entity } from '../types';
import { useEntityIdentityResolver, type EntityIdentity } from '../view-renderer/identity';
import {
  VERIFICATION_BADGE_VARIANT,
  entityColumnValueFormatter,
  identityKindLabelKey,
  identityVerificationLabelKey,
} from './identity-labels';
import { PresentationCard } from './PresentationCard';

export interface EntityCardRenderOptions {
  /** Group headers already carry this information visually. */
  showTypeChip?: boolean;
  /** Informational only: another visible loaded row has the same type/name. */
  possibleDuplicate?: boolean;
  /** Entity browse opts in; search and embedded cards omit this. */
  selectable?: boolean;
  isSelected?: boolean;
  isSelectionDisabled?: boolean;
  onSelectionChange?: (isSelected: boolean) => void;
}

export type EntityCardRenderer = (
  entity: Entity,
  onPress: (e: PressEvent) => void,
  options?: EntityCardRenderOptions
) => ReactNode;

function identityLabelsFor(
  entity: Entity,
  t: (key: string) => string
): EntityCardIdentityLabels | undefined {
  if (!entity.identityKind && !entity.verificationState) return undefined;
  return {
    kindLabel: entity.identityKind
      ? t(`entities:${identityKindLabelKey(entity.identityKind)}`)
      : null,
    verification: entity.verificationState
      ? {
          text: t(`entities:${identityVerificationLabelKey(entity.verificationState)}`),
          variant: VERIFICATION_BADGE_VARIANT[entity.verificationState],
        }
      : null,
  };
}

/** @param entityIds The entities the surface renders (favorite state is looked up for them). */
export function useEntityListCardRenderer(
  surface: EntityCardSurface,
  entityIds: readonly string[]
): EntityCardRenderer {
  const { t } = useI18n(['entities', 'common']);
  const identityFor = useEntityIdentityResolver();
  const { getActions } = useEntityCardActions(surface, entityIds);
  const formatColumnValue = useMemo(() => entityColumnValueFormatter((key) => t(key)), [t]);
  const { visibleFieldsByType } = useEntityFieldPreferences();
  const hideEmptyMetadataFields = useHideEmptyMetadataFields();

  return useCallback<EntityCardRenderer>(
    (entity, onPress, options = {}) => {
      const identity = identityFor(entity.entityTypeId);
      const model = entityCardModel(
        entity,
        identity.presentation,
        identity.label,
        identityLabelsFor(entity, t),
        formatColumnValue,
        visibleFieldsByType[entity.entityTypeId] ?? null
      );
      return (
        <EntityGridCard
          model={model}
          identity={identity}
          onPress={onPress}
          actions={getActions(model)}
          hideEmptyMetadataFields={hideEmptyMetadataFields}
          showTypeChip={options.showTypeChip}
          possibleDuplicate={options.possibleDuplicate}
          selectable={options.selectable}
          isSelected={options.isSelected}
          isSelectionDisabled={options.isSelectionDisabled}
          onSelectionChange={options.onSelectionChange}
        />
      );
    },
    [identityFor, t, formatColumnValue, visibleFieldsByType, getActions, hideEmptyMetadataFields]
  );
}

function EntityGridCard({
  model,
  identity,
  onPress,
  actions,
  hideEmptyMetadataFields,
  showTypeChip = true,
  possibleDuplicate = false,
  selectable = false,
  isSelected = false,
  isSelectionDisabled = false,
  onSelectionChange,
}: {
  model: EntityCardModel;
  identity: EntityIdentity;
  onPress: (e: PressEvent) => void;
  actions: GenericCardAction<EntityCardModel>[];
  hideEmptyMetadataFields: boolean;
  showTypeChip?: boolean;
  possibleDuplicate?: boolean;
  selectable?: boolean;
  isSelected?: boolean;
  isSelectionDisabled?: boolean;
  onSelectionChange?: (isSelected: boolean) => void;
}) {
  const config = useCardConfig();
  const cuedPosterUrl = useCuedPosterUrl(model.art);
  return (
    <PresentationCard
      model={model}
      identity={identity}
      aspectRatio={config.aspectRatio}
      thumbnailScale={config.thumbnailScale}
      showMetadata={config.showMetadata}
      hideEmptyMetadataFields={hideEmptyMetadataFields}
      showTypeChip={showTypeChip}
      possibleDuplicate={possibleDuplicate}
      selectable={selectable}
      isSelected={isSelected}
      isSelectionDisabled={isSelectionDisabled}
      onSelectionChange={onSelectionChange}
      cuedPosterUrl={cuedPosterUrl}
      onPress={onPress}
      actions={actions}
    />
  );
}

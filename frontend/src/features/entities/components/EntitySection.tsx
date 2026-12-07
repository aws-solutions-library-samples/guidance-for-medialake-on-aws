import { clsx } from 'clsx';
import { ChevronRight, ChevronDown, ArrowRight } from 'lucide-react';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { Button } from '@/config/design-system';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { useEntityActionsContext } from '../contexts';
import { entityCardModel, type EntityCardIdentityLabels } from '../model/entityCard';
import type { Entity } from '../types';
import { useEntityIdentityResolver } from '../view-renderer/identity';
import {
  VERIFICATION_BADGE_VARIANT,
  identityKindLabelKey,
  identityVerificationLabelKey,
} from './identity-labels';
import { PresentationCard } from './PresentationCard';
import { useCuedPosterResolver } from '../model/cuedPoster';

/**
 * Identity strings for one card.
 *
 * Kept OUT of `entityCardModel` because that module is deliberately free of the
 * catalog and of i18n (it takes a resolved `typeLabel` for the same reason). Returns
 * `undefined` — not an object of nulls — for a type with no identity model, so the
 * model's own `?? null` defaults apply and those cards are byte-identical to before.
 *
 * `identityKind` becomes the SUBTITLE only when the type's Presentation Block names
 * none: a list of People necessarily mixes real people with fictional characters and
 * unnamed recurring identities, and which one a row is matters more at a glance than
 * any other attribute — but an authored Block still wins, so this stays data-driven
 * rather than reintroducing per-type hardcoding.
 */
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

/**
 * Minimal section header shape. Loosened from the legacy `EntityTypeDefinition`
 * so registry-driven (and custom/tenant-authored) types — whose `id` is an
 * arbitrary slug — render without a fixed enum. Only id/name/icon are used here.
 */
interface SectionTypeDefinition {
  id: string;
  name: string;
  icon: string;
}

interface EntitySectionProps {
  typeDefinition: SectionTypeDefinition;
  entities: Entity[];
  isExpanded: boolean;
  onToggle: () => void;
  maxVisible?: number;
}

export function EntitySection({
  typeDefinition,
  entities,
  isExpanded,
  onToggle,
  maxVisible = 6,
}: EntitySectionProps) {
  const { t } = useI18n(['common', 'entities']);
  const { onEntityClick } = useEntityActionsContext();
  // ONE catalog subscription per section rather than one per card: a section can hold dozens
  // of cards and `useEntityIdentity` per card would be dozens of subscriptions to the same
  // shared query. The resolver is a plain function over an already-read catalog.
  const identityFor = useEntityIdentityResolver();
  const visibleEntities = isExpanded ? entities : entities.slice(0, maxVisible);
  /*
    Card models built ONCE, before the poster read, for two reasons: the identity was
    already resolved once per card here (it used to be three times), and the cued-poster
    resolver needs every art on the page up front so the filmstrip reads are per distinct
    ASSET rather than per card — twelve interviews out of one programme are one read.
  */
  const visibleCards = visibleEntities.map((entity) => {
    const identity = identityFor(entity.entityTypeId);
    return {
      entity,
      identity,
      model: entityCardModel(
        entity,
        identity.presentation,
        identity.label,
        identityLabelsFor(entity, t)
      ),
    };
  });
  const cuedPosterFor = useCuedPosterResolver(visibleCards.map((card) => card.model.art));
  const hasMore = entities.length > maxVisible;

  return (
    <div className="space-y-4">
      {/* Section Header */}
      <button
        onClick={onToggle}
        className={clsx(
          'w-full flex items-center justify-between p-3 rounded-xl',
          'surface-backdrop surface-noise border transition-all duration-200',
          'bg-[var(--surface-bg)] border-[var(--surface-border)]',
          'hover:bg-[var(--surface-bg-hover)]',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
        aria-expanded={isExpanded}
      >
        <div className="flex items-center gap-3">
          {/* Expand/Collapse Icon */}
          <ChevronRight
            className={clsx(
              'w-5 h-5 transition-transform duration-200 text-text-secondary',
              isExpanded && 'rotate-90'
            )}
          />

          {/* Type Icon */}
          <div
            className={clsx('flex items-center justify-center w-8 h-8 rounded-lg', 'bg-primary/10')}
          >
            <DynamicIcon icon={typeDefinition.icon} className="w-4.5 h-4.5 text-primary" />
          </div>

          {/* Type Name & Count */}
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold text-text">{typeDefinition.name}</h2>
            <span
              className={clsx(
                'px-2 py-0.5 rounded-full text-xs font-medium',
                'bg-surface-raised-bg text-text-secondary'
              )}
            >
              {entities.length}
            </span>
          </div>
        </div>

        {/* View All Link */}
        {hasMore && isExpanded && (
          <Link
            to="/metadata/entities"
            search={{ type: typeDefinition.id }}
            onClick={(e) => e.stopPropagation()}
            className={clsx(
              'flex items-center gap-1 text-sm font-medium text-primary',
              'hover:text-primary/80 transition-colors'
            )}
          >
            {t('ACTIONS.VIEW_ALL')}
            <ArrowRight className="w-3.5 h-3.5" />
          </Link>
        )}
      </button>

      {/* Section Content */}
      {isExpanded && (
        <div className="animate-fade-in overflow-hidden">
          {entities.length > 0 ? (
            <div
              className={clsx(
                'grid animate-fade-in-up gap-4',
                'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4'
              )}
            >
              {
                /*
                    ONE card component for every type. This used to render
                    `EntityCard`, whose header came from a registry hardcoding six slugs — so a
                    type authored in the Schema Builder got the generic `DefaultHeader` no matter
                    what its Presentation Block said. `PresentationCard` reads a model derived
                    from the Block, so the difference between types is DATA.

                    `CardConfigProvider` is gone with it: it existed to feed `EntityCard`'s
                    orientation/metadata switches, and this card has neither.

                    Identity (kind + verification) rides the same model rather than a second
                    component or a header-slot special case — see `identityLabelsFor` above.
                  */
                visibleCards.map(({ entity, identity, model }) => (
                  <PresentationCard
                    key={entity.id}
                    model={model}
                    identity={identity}
                    // The frame at this entity's cue, when it has one — resolved ONCE for
                    // the page (one filmstrip read per distinct asset), because the card
                    // itself must stay renderable without a `QueryClient`.
                    cuedPosterUrl={cuedPosterFor(model.art)}
                    onPress={() => onEntityClick?.(entity)}
                  />
                ))
              }
            </div>
          ) : (
            <div
              className={clsx(
                'flex flex-col items-center justify-center py-12 rounded-xl',
                'surface-backdrop surface-noise border',
                'bg-[var(--surface-bg)] border-[var(--surface-border)]'
              )}
            >
              <DynamicIcon
                icon={typeDefinition.icon}
                className="w-12 h-12 text-text-secondary mb-3"
              />
              <p className="text-text-secondary text-sm">
                {t('ENTITIES.NO_ENTITIES_FOUND', {
                  type: typeDefinition.name.toLowerCase(),
                })}
              </p>
            </div>
          )}

          {/* Show More Button (when collapsed and there are more) */}
          {!isExpanded && hasMore && (
            <div className="flex justify-center mt-4">
              <Button variant="ghost" size="sm" onPress={onToggle} className="bg-surface-bg">
                {t('ACTIONS.SHOW_MORE', { count: entities.length - maxVisible })}
                <ChevronDown className="w-4 h-4" />
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

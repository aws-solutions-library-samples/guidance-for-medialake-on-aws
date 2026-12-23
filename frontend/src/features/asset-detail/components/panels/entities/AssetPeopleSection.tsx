/**
 * Who appears in this asset, ranked by screen time.
 *
 * The aggregated counterpart to the `appearances.people` segment lane. The lane already
 * renders on the timeline and in the Segment Metadata tab — it is namespace-agnostic and
 * discovers lanes on its own — and it answers *when* somebody is on screen. It cannot
 * answer *who is in this asset* without a client reading and grouping every row of every
 * version, which is the first question somebody opening an asset actually asks.
 *
 * So this is a rollup read, not a lane read. The drill-down to the timecoded evidence is
 * the existing "view in segments" cross-link that already sits in this tab; adding a second
 * one here would be two buttons to the same place.
 *
 * **Rendered for stills as well as timed media.** An image's appearances are zero-length
 * ranges at t=0, so there is no timeline to cross-link into, but "who is in this photo" is
 * still the question — and this list does not depend on the media being timed.
 */

import { memo } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { useI18n } from '@/i18n';
import { useAssetPeople, type AssetPerson } from '@/features/entities';
import { PanelCollectionRow } from '@/shared/components/panel';
import { Button } from '@/shared/components/ui/primitives';
import { formatDuration } from '@/shared/utils';

export interface AssetPeopleSectionProps {
  assetId: string;
}

/**
 * Screen time as a human duration.
 *
 * Locale-aware through `formatDuration`; a hardcoded `Xm Ys` would read wrongly in French.
 * A still's zero-length appearance renders as `0s`, which is honest — it says "present"
 * rather than pretending to a duration the picture does not have.
 */
function screenTime(ms: number): string {
  return formatDuration(ms / 1000) || '0s';
}

/**
 * A person's display label.
 *
 * Falls back to the id: a person whose entity has been erased is kept in the list without a
 * name, because dropping the row would make the screen-time totals not add up. Showing
 * which id it was is more useful than a blank cell.
 */
function personLabel(person: AssetPerson, unnamed: string): string {
  return person.name || person.entityId || unnamed;
}

export const AssetPeopleSection = memo(function AssetPeopleSection({
  assetId,
}: AssetPeopleSectionProps) {
  const { t } = useI18n(['assets']);
  const navigate = useNavigate();
  const { data: people = [], isLoading, isError } = useAssetPeople(assetId);

  // Nothing to say, and nothing to apologise for. An asset with no faces in it is the
  // common case across a library, and a deployment without the rollup route at all is the
  // same non-answer — neither should grow a panel or an error card.
  if (isError) return null;
  if (!isLoading && people.length === 0) return null;

  return (
    <section data-testid="asset-people">
      <h4 className="mb-1 text-[10px] font-extrabold uppercase tracking-widest text-text-tertiary">
        {t('DETAIL.SHELL.ENTITIES.PEOPLE_COUNT', { count: people.length })}
      </h4>

      {isLoading ? (
        <p className="p-2 text-sm text-text-tertiary">{t('APP.LOADING')}</p>
      ) : (
        <div className="rounded-lg border border-border bg-surface/60 px-2.5 py-1">
          {people.map((person) => (
            <PanelCollectionRow
              key={person.entityId}
              onAction={
                person.entityId
                  ? () =>
                      navigate({
                        to: '/metadata/entities/$entityId',
                        params: { entityId: person.entityId },
                      })
                  : undefined
              }
              className="flex items-center gap-2 py-1.5 text-xs"
              data-testid={`asset-person-${person.entityId}`}
            >
              <span
                className="min-w-0 flex-1 truncate text-text"
                title={personLabel(person, t('DETAIL.SHELL.ENTITIES.PERSON_UNNAMED'))}
              >
                {personLabel(person, t('DETAIL.SHELL.ENTITIES.PERSON_UNNAMED'))}
              </span>
              <span className="whitespace-nowrap text-[10px] text-text-tertiary">
                {screenTime(person.screenTimeMs)}
                {' · '}
                {t('DETAIL.SHELL.ENTITIES.PERSON_APPEARANCES', {
                  count: person.appearanceCount,
                })}
              </span>
              <Button
                variant="ghost"
                size="sm"
                onPress={() =>
                  navigate({
                    to: '/metadata/entities/$entityId',
                    params: { entityId: person.entityId },
                  })
                }
                aria-label={t('DETAIL.SHELL.ENTITIES.OPEN_ENTITY_LABEL', {
                  name: personLabel(person, t('DETAIL.SHELL.ENTITIES.PERSON_UNNAMED')),
                })}
                className="h-6 min-w-0 px-2 text-[10px]"
                isDisabled={!person.entityId}
              >
                {t('DETAIL.SHELL.ENTITIES.OPEN')}
              </Button>
            </PanelCollectionRow>
          ))}
        </div>
      )}
    </section>
  );
});

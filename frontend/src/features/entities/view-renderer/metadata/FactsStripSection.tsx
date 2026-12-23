/**
 * `facts-strip` — one compact row of key facts: up to six, each a small label over a value.
 *
 * Founded, headquarters and type on an organization; born and nationality on a person. It
 * binds `namespace` + `fields` exactly like `field-group` and resolves them through the same
 * model (`metadataSectionModel.factsOf` → `fieldGroupNamespace` / `sectionFieldEntries`), so
 * a fact shows the value a field group bound to the same fields would. What it is NOT is a
 * second metadata card:
 *
 * - **Read-only.** No ✎, no version pill, no candidate banner. A governed namespace's
 *   versioning affordances live on `metadata-table` and `field-group`; a strip is a
 *   glanceable summary and offers none. `inlineEditing` is not read here, and the contract
 *   table does not declare it for this component.
 * - **A fact with no value is not drawn.** If none has a value the section is the designed
 *   empty state, not a row of dashes.
 * - **No `fields`, no strip.** There is no "all fields" mode (that is `metadata-table`), so
 *   a section with no authored fields is the authoring gap.
 *
 * Labels are the author's field keys verbatim, as `EditableField` does ("never re-cased").
 * Facts wrap on narrow widths: a flex-wrap row rather than a grid, because the strip's
 * height is a function of label widths nothing here can measure — the skeleton reserves one
 * row's height and a wrap settles inside the section.
 *
 * Before `entity` lands the frame cannot tell a missing value from an unread one, so it
 * draws the skeleton the lazy placeholder reserved, never the empty state (which claims
 * "there is nothing here").
 */

import { useI18n } from '@/i18n';
import { Skeleton } from '@/shared/components/ui/primitives';
import { formatMetadataValue } from '../../components/entity-metadata-model';
import type { ViewComponentProps } from '../componentContract';
import { useReportSectionEmpty } from '../SectionVisibilityContext';
import { sectionSkeletonHeight } from '../sectionSkeletons';
import { SupportEmptyBlock, SupportGapBlock } from '../support/SupportChrome';
import { factsOf } from './metadataSectionModel';

/** A value is a fact only when it formats to something other than the em-dash filler. */
function factText(value: unknown): string | null {
  const text = formatMetadataValue(value);
  return text === '—' || text.trim() === '' ? null : text;
}

export function FactsStripSection({ section, entity }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const facts = factsOf(section, entity, factText);
  // Empty only once the entity has loaded and a BOUND strip has no fact with a value: an
  // unbound strip is an authoring gap, which the page must keep showing.
  useReportSectionEmpty(section, entity !== undefined && facts !== null && facts.length === 0);

  if (facts === null) {
    return (
      <SupportGapBlock
        testId={`facts-strip-unbound-${section.id}`}
        title={t('VIEW_RENDERER.FACTS_UNBOUND')}
        description={t('VIEW_RENDERER.FACTS_UNBOUND_DESC')}
      />
    );
  }

  if (entity === undefined) {
    return (
      <div data-testid={`facts-strip-pending-${section.id}`}>
        <Skeleton variant="rectangular" height={`${sectionSkeletonHeight(section)}px`} />
      </div>
    );
  }

  if (facts.length === 0) {
    return (
      <SupportEmptyBlock
        testId={`facts-strip-empty-${section.id}`}
        title={t('VIEW_RENDERER.FACTS_EMPTY')}
        description={t('VIEW_RENDERER.FACTS_EMPTY_DESC')}
      />
    );
  }

  return (
    <dl
      className="flex flex-wrap gap-x-6 gap-y-2"
      data-testid={`facts-strip-${section.id}`}
      data-fact-count={facts.length}
    >
      {facts.map((fact) => (
        <div
          key={fact.field}
          className="flex min-w-0 max-w-full flex-col gap-0.5"
          data-testid={`facts-strip-fact-${section.id}-${fact.field}`}
        >
          <dt className="truncate font-mono text-micro-1 font-semibold text-ev-micro-muted">
            {fact.field}
          </dt>
          <dd className="min-w-0 break-words text-[12px] font-semibold text-text">{fact.text}</dd>
        </div>
      ))}
    </dl>
  );
}

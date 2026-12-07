/**
 * `metadata-table` — ONE governed namespace, **all** its fields.
 *
 * The first of the twelve registry keys to stop being a `SectionStub`. Its
 * counterpart is `FieldGroupSection`; the two share `MetadataCard` and differ only
 * in which fields they hand it, which is the whole distinction (recorded in
 * `metadataSectionModel.ts`, because the contract cannot express it).
 *
 * Overflow past {@link VISIBLE_FIELDS} collapses behind the bottom-LEFT
 * `＋N more fields` pill — the design system's Episode reference card is "Episode details (+9
 * fields, 3 versions, candidate banner)", which is exactly this shape.
 *
 * ## A table with no `bindings.namespace` is an honest gap, not an empty card
 *
 * This component's entire subject is one namespace. Without one there is nothing
 * to read, no version chain to show and no grant to check — so it says so, in the
 * same visibly-unfinished register as `SectionStub`, rather than rendering a card
 * about nothing. `bindings` is an open object in the contract, so a definition can
 * legitimately arrive without the key (the builder is a later change).
 */

import { useI18n } from '@/i18n';
import type { ViewComponentProps } from '../componentContract';
import { AUTHORING_GAP_CLASS } from '../emptyBlocks';
import { MetadataCard } from './MetadataCard';
import { VISIBLE_FIELDS, namespaceBinding, sectionFieldEntries } from './metadataSectionModel';

export function MetadataTableSection({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const namespace = namespaceBinding(section);

  if (namespace === null) {
    return (
      <div className={AUTHORING_GAP_CLASS} data-testid={`metadata-unbound-${section.id}`}>
        <p className="text-xs font-medium text-text-secondary">
          {t('VIEW_RENDERER.METADATA_UNBOUND')}
        </p>
        <p className="mt-1 text-micro-1 text-ev-micro-muted">
          {t('VIEW_RENDERER.METADATA_UNBOUND_DESC')}
        </p>
      </div>
    );
  }

  return (
    <MetadataCard
      section={section}
      entityId={entityId}
      entity={entity}
      summary={summary}
      namespace={namespace}
      // ALL of the namespace's fields — `bindings.fields` is the field group's
      // channel, not this one's, so a table never curates.
      entries={sectionFieldEntries({ ...section, bindings: { namespace } }, entity)}
      fieldLimit={VISIBLE_FIELDS}
    />
  );
}

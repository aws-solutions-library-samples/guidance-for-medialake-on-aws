/**
 * The heading a section draws when its definition gives it no `label`.
 *
 * A shipped page may leave labels out on purpose, so each section reads in the reader's
 * language (the story page does). That only works when every component has a default. Two
 * had none, so the story page drew two cards titled "Section": the fallback word for "this
 * has no name", above the summary and above the related-entities panel.
 *
 * | Component, no label | Heading |
 * |---|---|
 * | a relationship list with a known default | that default (`relationshipSectionHeading`) |
 * | `entity-graph`, `graph-launcher` | "Related entities" |
 * | fields section bound to ONE field | that field's name, humanized ("Summary") |
 * | fields section bound to several, or to a whole namespace | "Details" |
 * | anything else | the untitled fallback |
 *
 * A fields section is `field-group`, `metadata-table` or `facts-strip`. The single-field
 * heading is humanized the way a table column header is; the field's key inside the card
 * is still drawn verbatim.
 */

import { humanizeFieldName } from '../components/entity-metadata-model';
import { relationshipSectionHeading } from './relationships/relationshipSectionModel';
import type { ViewSectionDefinition } from './types';

const FIELD_COMPONENTS = new Set(['field-group', 'metadata-table', 'facts-strip']);
const GRAPH_COMPONENTS = new Set(['entity-graph', 'graph-launcher']);

/** The fields a fields-section binds, as authored: non-blank strings only. */
function boundFields(section: ViewSectionDefinition): string[] {
  const fields = (section.bindings as { fields?: unknown } | undefined)?.fields;
  if (!Array.isArray(fields)) return [];
  return fields.filter(
    (field): field is string => typeof field === 'string' && field.trim() !== ''
  );
}

export function sectionHeading(
  section: ViewSectionDefinition,
  t: (key: string) => string,
  untitled: string
): string {
  if (section.label) return section.label;
  const relationship = relationshipSectionHeading(section, t, '');
  if (relationship !== '') return relationship;
  if (GRAPH_COMPONENTS.has(section.component)) {
    return t('VIEW_RENDERER.DEFAULT_PAGE.RELATED_ENTITIES');
  }
  if (FIELD_COMPONENTS.has(section.component)) {
    const fields = boundFields(section);
    if (fields.length === 1) return humanizeFieldName(fields[0]) || untitled;
    return t('VIEW_RENDERER.DEFAULT_HEADING_DETAILS');
  }
  return untitled;
}

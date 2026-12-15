/**
 * The default page: a view definition generated for a type that has no designed one.
 *
 * ## Why this exists
 *
 * Resolution has three rungs: the tenant's view, the platform's view, and a fallback
 * with no body. The fallback used to be drawn by a second, hand-coded screen
 * (`LegacyEntityDetail`), so an entity of a type nobody had designed a page for opened in
 * a different product: another header, one unpaged table of every relationship, no
 * provenance control. Two screens for one job also meant every page-level feature had to
 * be built twice, and twice one of them was forgotten.
 *
 * The page renderer draws whatever definition it is handed. So the fallback rung now
 * hands it one, built here from what the entity actually holds, and the same shell, the
 * same sections and the same header draw every entity page.
 *
 * ## What it is built from
 *
 * Only reads the page already makes, so the default page costs no request of its own:
 *
 * - the **context summary**'s relationship counts, one row per `(relationshipType,
 *   direction)`, which says which relationship sections would have rows;
 * - the **relationship-type catalog**, for each section's heading;
 * - the **entity**'s own metadata map, for its governed namespaces and loose fields.
 *
 * ## Rules
 *
 * - **Nothing empty is placed.** A relationship type with no links, an entity with no
 *   assets or no metadata: no section. A designed page keeps an empty section because its
 *   author placed it; nobody placed these, so an empty one would only be noise. An entity
 *   that holds nothing at all gets the header alone, and linking stays reachable from
 *   the header's `⋯` menu.
 * - **Every section has a heading.** A section with no label reads "Section".
 * - **Largest first.** Relationship sections are ordered by how many links they hold, so
 *   the page opens on what the entity is mostly connected to.
 * - **Lists preview and page.** Each relationship section shows a short preview with
 *   "View all", so an entity with hundreds of links stays a few screens tall.
 * - **The direction is stated, never derived.** The summary names the direction of each
 *   count, so it is bound on the section (`bindings.direction`). Deriving it from the
 *   catalog cannot tell the two directions of a self-referential type apart.
 *
 * The result is a plain {@link ViewDefinitionBody}: nothing downstream knows it was
 * generated, which is the point.
 */

import type { ContextSummary, RelationshipTypeOption } from '../api';
import { isNamespacePayload } from '../components/entity-metadata-model';
import type { Entity } from '../types';
import type { ViewDefinitionBody, ViewSectionDefinition } from './types';

/** Rows a relationship section shows before "View all". */
const RELATIONSHIP_PREVIEW = 5;
/** The largest relationship section opens the page, so it previews a few more. */
const LEAD_RELATIONSHIP_PREVIEW = 8;
const RELATIONSHIP_PAGE_SIZE = 25;

/** The headings the generator cannot read from data. Supplied i18n'd by the caller. */
export interface DefaultViewLabels {
  /** Heading for the entity's loose (ungoverned) metadata fields. */
  otherDetails: string;
  assets: string;
  relatedEntities: string;
}

export interface DefaultViewInput {
  entityTypeId: string;
  /** The entity read. Absent while it is in flight: metadata sections wait for it. */
  entity?: Pick<Entity, 'metadata'>;
  /** The context summary. Absent while in flight or when it failed. */
  summary?: Pick<ContextSummary, 'counts'>;
  /** The relationship-type catalog. Absent while in flight: headings are humanized ids. */
  relationshipTypes?: readonly RelationshipTypeOption[];
  labels: DefaultViewLabels;
  /** A namespace's name as a person knows it (`useNamespaceLabel`). */
  namespaceLabel: (namespace: string) => string;
}

/** `has-key-entity` → `Has key entity`: a heading for a type the catalog has not named. */
function humanizeId(id: string): string {
  const words = id.replace(/[-_.]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : id;
}

/** A stable, id-safe slug: section ids are DOM anchors and React keys. */
function slug(value: string): string {
  return (
    value
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'x'
  );
}

/**
 * A relationship section's heading.
 *
 * The catalog names a type from its source's side (`displayName`) and from its target's
 * side (`reverseLabel`). An incoming section is read from the target's side, so it takes
 * the reverse label when the type has one.
 */
function relationshipLabel(
  relationshipType: string,
  direction: string,
  catalog: readonly RelationshipTypeOption[] | undefined
): string {
  const wanted = relationshipType.trim().toLowerCase();
  const option = catalog?.find((candidate) => candidate.id.trim().toLowerCase() === wanted);
  if (!option) return humanizeId(relationshipType);
  const reverse = option.reverseLabel?.trim();
  if (direction === 'incoming' && reverse) return reverse;
  return option.displayName?.trim() || humanizeId(relationshipType);
}

/** The summary's non-empty `(relationshipType, direction)` rows, largest first. */
function relationshipGroups(summary: DefaultViewInput['summary']) {
  return [...(summary?.counts?.relationships ?? [])]
    .filter(
      (row) =>
        row.count > 0 &&
        typeof row.relationshipType === 'string' &&
        row.relationshipType !== '' &&
        (row.direction === 'incoming' || row.direction === 'outgoing')
    )
    .sort(
      (a, b) =>
        b.count - a.count ||
        a.relationshipType.localeCompare(b.relationshipType) ||
        a.direction.localeCompare(b.direction)
    );
}

/** The definition a type with no designed page is drawn from. */
export function defaultViewBody({
  entityTypeId,
  entity,
  summary,
  relationshipTypes,
  labels,
  namespaceLabel,
}: DefaultViewInput): ViewDefinitionBody {
  const metadata = entity?.metadata ?? {};
  const namespaces = Object.keys(metadata)
    .filter((key) => isNamespacePayload(metadata[key]))
    .sort((a, b) => a.localeCompare(b));
  const hasLooseFields = Object.keys(metadata).some((key) => !isNamespacePayload(metadata[key]));
  const groups = relationshipGroups(summary);
  const assetTotal = summary?.counts?.assets?.total ?? 0;

  // The side column: what the entity IS (its metadata) and its media.
  const side: ViewSectionDefinition[] = [
    ...namespaces.map((namespace): ViewSectionDefinition => ({
      id: `default-metadata-${slug(namespace)}`,
      component: 'metadata-table',
      label: namespaceLabel(namespace),
      bindings: { namespace },
    })),
    ...(hasLooseFields
      ? [
          {
            id: 'default-other-details',
            // No bindings: a field group with none renders every loose field.
            component: 'field-group',
            label: labels.otherDetails,
          } satisfies ViewSectionDefinition,
        ]
      : []),
    ...(assetTotal > 0
      ? [
          {
            id: 'default-assets',
            component: 'asset-gallery',
            label: labels.assets,
            style: { aspect: '16:9' },
          } satisfies ViewSectionDefinition,
        ]
      : []),
  ];

  const relationships = groups.map((group, index): ViewSectionDefinition => ({
    id: `default-rel-${slug(group.relationshipType)}-${group.direction}`,
    component: 'relationship-list',
    label: relationshipLabel(group.relationshipType, group.direction, relationshipTypes),
    bindings: { direction: group.direction },
    relationshipProfile: {
      relationshipType: group.relationshipType,
      renderer: 'list',
      targetFields: ['name'],
      pageSize: RELATIONSHIP_PAGE_SIZE,
      previewSize: index === 0 ? LEAD_RELATIONSHIP_PREVIEW : RELATIONSHIP_PREVIEW,
    },
  }));

  /*
    Placement. The largest relationship section leads at full width. Below it the page is
    two columns: relationships on the left and the side column on the right. With no side
    column the remaining relationships fill both, alternating, so the right half of the
    page is not left blank.
  */
  const [lead, ...rest] = relationships;
  const sections: ViewSectionDefinition[] = [];
  if (lead) sections.push({ ...lead, placement: { zone: 'a', span: 2 } });
  rest.forEach((section, index) => {
    const zone = side.length > 0 || index % 2 === 0 ? 'a' : 'b';
    sections.push({ ...section, placement: { zone } });
  });
  // With no relationships at all the side column is the page, so it takes the left.
  const sideZone = relationships.length > 0 ? 'b' : 'a';
  side.forEach((section) => sections.push({ ...section, placement: { zone: sideZone } }));

  // Every relationship type at once, as a table or a graph: the one section that answers
  // "everything this entity is related to". Placed only when there is something to show.
  if (relationships.length > 0) {
    sections.push({
      id: 'default-related-entities',
      component: 'entity-graph',
      label: labels.relatedEntities,
      placement: { zone: 'a', span: 2 },
    });
  }

  return {
    schemaVersion: '1',
    entityTypeId,
    arrangement: 'stacked',
    header: { titleBinding: 'name', keyArt: false, aspect: '16:10', breadcrumb: false },
    sections,
    graph: { enabled: relationships.length > 0, defaultDepth: 2, allowedDepths: [1, 2, 3] },
    actions: [],
  };
}

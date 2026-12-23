/**
 * The Relationship Profile form: type, renderer, field pickers, sort, and the two sizes.
 *
 * ## The renderer select offers what the renderer can DRAW
 *
 * The contract's `renderer` enum has six members and `rendererOf` branches on three:
 * `cards` and `map-linked-cards` are distinct, and `table` / `timeline` /
 * `sequence-strip` all degrade to `list` with a logged warning. Offering all six would put
 * three options on screen that quietly do the same thing as a fourth — the definition of a
 * control that lies. So the select offers the three that behave, and a definition that
 * already carries one of the degrading values keeps it as a visible option with a note,
 * rather than being silently rewritten by opening the inspector.
 *
 * ## The sort field select offers the two the server accepts
 *
 * `resolveSort` accepts `createdAt` and `title` only — anything else is dropped with a log
 * because the section route would 400 it. No semantic rule catches it, so a free-text sort
 * field would be an authoring hole with no refusal anywhere: the section would just come
 * back unsorted.
 *
 * ## The two sizes cannot be authored into `ENTITYVIEW-018`
 *
 * The preview input is capped at the EFFECTIVE page size — `pageSize` when present, the
 * contract's own 25 when absent, which is the same substitution the server's rule makes.
 * Capping the input is only half of it: lowering `pageSize` afterwards would leave a
 * previously-legal preview above the new ceiling, so `setRelationshipProfile` reconciles the
 * pair on every patch. The form cannot reach the finding by any order of edits.
 *
 * ## `edgeFields` picks from the contract's declared edge fields
 *
 * The relationship-type catalog carries each contract's field summary (`edgeFields`), so the rows are a picker over the fields the links actually
 * carry — the SECOND hop's when `via` is set, because those are the edges the rows are.
 * Before that no endpoint exposed a relationship's fields, the rows were free text, and
 * the relationship table rendered one column per entry, so a mistyped name shipped an
 * always-empty column under a confident header. A contract the catalog lists without a
 * summary keeps the free-text rows, and `ENTITYVIEW-028` still refuses a wrong name at save.
 *
 * ## A table has ONE list of columns
 *
 * On a `relationship-table` the two field pickers are replaced by the columns editor
 * (`TableColumnsEditor`, `relationshipProfile.tableColumns`): the linked item's type and
 * fields, the link's fields, a length and who linked it, in the order the table draws them.
 *
 * ## A map or a timeline reads a profile as a SOURCE
 *
 * Titled "Related entities" there, beside the bindings group's "Own fields": the profile
 * plots a relationship's located counterparts (a map) or draws its edges as bars (a
 * timeline). Those components read the edge fields, the sort and the page size — and no
 * renderer, target fields or preview size, so those three are not offered.
 */

import { useI18n } from '@/i18n';
import { Button, Input } from '@/shared/components/ui/primitives';
import {
  RELATIONSHIP_PREVIEW_DEFAULTS,
  SECTION_SORT_FIELDS,
  type ViewSectionDefinition,
} from '@/features/entities/view-renderer';
import type { CapabilitiesDocument } from '@/shared/api/capabilities';
import type { RelationshipTypeOption } from '@/features/entities/api';
import {
  hasDualSources,
  readsRelationshipProfile,
  storyRendererMismatch,
} from '../../model/componentCapabilities';
import { DEFAULT_PAGE_SIZE } from '../../model/composition';
import {
  counterpartTypes,
  edgeFieldOptionsFor,
  fieldOptionsForTypes,
  type FieldOption,
} from '../../model/fieldCatalog';
import { registryProvenance } from '../../model/provenance';
import {
  ControlLabel,
  FieldRowList,
  Group,
  Hint,
  ProvenanceTag,
  SelectField,
} from './InspectorControls';
import type { AnchoredFinding } from '../../model/findings';
import { entityCounterparts } from '../../model/tableColumns';
import { TableColumnsEditor } from './TableColumnsEditor';

/** The renderers `rendererOf` actually branches on. */
const DISTINCT_RENDERERS = ['list', 'cards', 'chips', 'tiles', 'map-linked-cards'] as const;
/** The story renderers, each offered only on its own relationship type (ENTITYVIEW-046). */
const STORY_RENDERERS = ['parts', 'proposals'] as const;
/** The rest of the contract enum — accepted, but drawn as a list. */
const DEGRADING_RENDERERS = ['table', 'timeline', 'sequence-strip'] as const;

/** The contract's page-size bounds. */
const MIN_PAGE_SIZE = 1;
const MAX_PAGE_SIZE_CONTRACT = 100;

export interface RelationshipProfileGroupProps {
  section: ViewSectionDefinition;
  entityTypeId: string;
  capabilities: CapabilitiesDocument | undefined;
  relationshipTypes: RelationshipTypeOption[] | undefined;
  /** This section's findings; a table column's are drawn beside the column. */
  findings?: readonly AnchoredFinding[];
  onSetProfile: (sectionId: string, patch: Record<string, unknown>) => void;
}

export function RelationshipProfileGroup({
  section,
  entityTypeId,
  capabilities,
  relationshipTypes,
  findings,
  onSetProfile,
}: RelationshipProfileGroupProps) {
  const { t } = useI18n('entities');
  if (!readsRelationshipProfile(section.component)) return null;

  const profile = section.relationshipProfile;
  const selected = relationshipTypes?.find((option) => option.id === profile?.relationshipType);
  const counterparts = counterpartTypes(selected, entityTypeId);
  const targetOptions = fieldOptionsForTypes(capabilities, counterparts);
  // The contract whose EDGES the rows are: the second hop when `via` is set.
  const rowContractId = profile?.via?.relationshipType ?? profile?.relationshipType;
  const edgeOptions = edgeFieldOptionsFor(
    relationshipTypes?.find((option) => option.id === rowContractId)
  );
  const renderer = profile?.renderer;
  const rendererItems = [
    ...DISTINCT_RENDERERS.map((id) => ({
      id,
      label: t(`VIEW_BUILDER.RENDERER.${rendererKey(id)}`),
    })),
    // A story renderer on its own relationship type, or when the document already carries
    // it (so a stored value is explained rather than silently blank).
    ...STORY_RENDERERS.filter(
      (id) => renderer === id || !storyRendererMismatch(id, profile?.relationshipType ?? undefined)
    ).map((id) => ({ id, label: t(`VIEW_BUILDER.RENDERER.${rendererKey(id)}`) })),
    // Only if the document already carries one: an option that draws the same as `list`
    // belongs on screen when it explains a stored value, and nowhere else.
    ...(renderer && (DEGRADING_RENDERERS as readonly string[]).includes(renderer)
      ? [{ id: renderer, label: t(`VIEW_BUILDER.RENDERER.${rendererKey(renderer)}`) }]
      : []),
  ];
  const effectivePageSize = profile?.pageSize ?? DEFAULT_PAGE_SIZE;

  return (
    <Group
      // On a map or a timeline the profile is the SECOND source beside the section's own
      // fields, and is named for what it plots rather than for its contract key.
      title={
        hasDualSources(section.component)
          ? t('VIEW_BUILDER.INSPECTOR.PROFILE_GROUP_RELATED')
          : t('VIEW_BUILDER.INSPECTOR.PROFILE_GROUP')
      }
      testId="inspector-profile-group"
    >
      {relationshipTypes === undefined ? (
        <Hint testId="inspector-profile-catalog-unknown">
          {t('VIEW_BUILDER.INSPECTOR.RELATIONSHIPS_UNKNOWN')}
        </Hint>
      ) : (
        <SelectField
          label={t('VIEW_BUILDER.INSPECTOR.RELATIONSHIP_FIELD')}
          items={relationshipTypes.map((option) => ({
            id: option.id,
            label: option.displayName || option.id,
          }))}
          value={profile?.relationshipType ?? null}
          onChange={(key) => onSetProfile(section.id, { relationshipType: key })}
          testId="inspector-profile-relationship"
          /* Naming the consequence, because it is not "clear this field": the type is the
             one required key in the block, so clearing it removes the whole profile. */
          clearLabel={t('VIEW_BUILDER.INSPECTOR.CLEAR_RELATIONSHIP')}
        />
      )}

      {profile === undefined ? (
        <Hint testId="inspector-profile-unbound">
          {t('VIEW_BUILDER.INSPECTOR.PROFILE_UNBOUND')}
        </Hint>
      ) : (
        <>
          {selected !== undefined ? (
            <Hint testId="inspector-profile-endpoints">
              {t('VIEW_BUILDER.INSPECTOR.RELATIONSHIP_ENDPOINTS', {
                endpoints: [...new Set([...selected.sourceTypes, ...selected.targetTypes])]
                  .sort()
                  .join(', '),
              })}
            </Hint>
          ) : null}

          {/* A second hop is offered wherever rows are drawn from the profile — not on the
              two components that draw one fixed first-hop shape (ENTITYVIEW-012 there). */}
          {relationshipTypes !== undefined &&
          section.component !== 'hierarchy-cards' &&
          section.component !== 'sequence-strip' ? (
            <ViaControls
              section={section}
              relationshipTypes={relationshipTypes}
              onSetProfile={onSetProfile}
            />
          ) : null}

          {/* `hierarchy-cards` reads the TYPE only — it draws the ancestor chain off the
              summary — so offering it a renderer, sort or page size would be offering
              controls its component ignores. */}
          {section.component === 'hierarchy-cards' ? (
            <Hint testId="inspector-profile-hierarchy-note">
              {t('VIEW_BUILDER.INSPECTOR.PROFILE_HIERARCHY_NOTE')}
            </Hint>
          ) : section.component === 'segment-bar' ? (
            /*
              A segment bar reads the relationship as ROWS it places on a time bar: the sort
              (track order), the page size and the preview size (how many links load before
              "View all ›"). It reads no renderer, target fields or edge fields — the range
              fields are bindings, offered in the Bindings group.
            */
            <>
              <Hint testId="inspector-profile-segments-note">
                {t('VIEW_BUILDER.INSPECTOR.PROFILE_SEGMENTS_NOTE')}
              </Hint>
              <SortControls
                sectionId={section.id}
                sort={profile.sort}
                onSetProfile={onSetProfile}
              />
              <NumberField
                label={t('VIEW_BUILDER.INSPECTOR.PAGE_SIZE_FIELD')}
                value={profile.pageSize}
                min={MIN_PAGE_SIZE}
                max={MAX_PAGE_SIZE_CONTRACT}
                onChange={(value) => onSetProfile(section.id, { pageSize: value })}
                testId="inspector-profile-page-size"
                provenanceValue={profile.pageSize}
              />
              <NumberField
                label={t('VIEW_BUILDER.INSPECTOR.PREVIEW_SIZE_FIELD')}
                value={profile.previewSize}
                min={MIN_PAGE_SIZE}
                max={effectivePageSize}
                onChange={(value) => onSetProfile(section.id, { previewSize: value })}
                testId="inspector-profile-preview-size"
                provenanceValue={profile.previewSize}
              />
              <Hint testId="inspector-profile-size-note">
                {t('VIEW_BUILDER.INSPECTOR.PREVIEW_SIZE_HINT', {
                  preview: profile.previewSize ?? RELATIONSHIP_PREVIEW_DEFAULTS.segments,
                  page: effectivePageSize,
                })}
              </Hint>
            </>
          ) : hasDualSources(section.component) ? (
            /*
              A map or a timeline reads the relationship as a SOURCE: the edge fields (the first closed-vocabulary one colours pins and bars),
              the sort (pin numbering, lane order) and the page size (how many rows it
              draws). It draws no list, so a renderer, target fields and a preview size
              would be three controls nothing reads.
            */
            <>
              <Hint testId="inspector-profile-source-note">
                {section.component === 'map'
                  ? t('VIEW_BUILDER.INSPECTOR.PROFILE_MAP_NOTE')
                  : t('VIEW_BUILDER.INSPECTOR.PROFILE_TIMELINE_NOTE')}
              </Hint>
              <EdgeFieldRows
                values={profile.edgeFields ?? []}
                options={edgeOptions}
                onChange={(next) => onSetProfile(section.id, { edgeFields: next })}
                categoryHint
              />
              <SortControls
                sectionId={section.id}
                sort={profile.sort}
                onSetProfile={onSetProfile}
              />
              <NumberField
                label={t('VIEW_BUILDER.INSPECTOR.PAGE_SIZE_FIELD')}
                value={profile.pageSize}
                min={MIN_PAGE_SIZE}
                max={MAX_PAGE_SIZE_CONTRACT}
                onChange={(value) => onSetProfile(section.id, { pageSize: value })}
                testId="inspector-profile-page-size"
                provenanceValue={profile.pageSize}
              />
              <Hint testId="inspector-profile-page-note">
                {t('VIEW_BUILDER.INSPECTOR.PROFILE_PAGE_NOTE', { page: effectivePageSize })}
              </Hint>
            </>
          ) : (
            <>
              <SelectField
                label={t('VIEW_BUILDER.INSPECTOR.RENDERER_FIELD')}
                items={rendererItems}
                value={renderer ?? null}
                onChange={(key) => onSetProfile(section.id, { renderer: key })}
                testId="inspector-profile-renderer"
              />
              {renderer && (DEGRADING_RENDERERS as readonly string[]).includes(renderer) ? (
                <Hint testId="inspector-profile-renderer-degrades">
                  {t('VIEW_BUILDER.INSPECTOR.RENDERER_DEGRADES', { renderer })}
                </Hint>
              ) : null}

              {section.component === 'relationship-table' ? (
                /*
                  A table's columns are ONE ordered list (`tableColumns`): the linked
                  item's type and fields, the link's fields, a length, who linked it. The
                  two field pickers below would be a second and third place to say the
                  same thing, so the table gets the list and nothing else.
                */
                <TableColumnsEditor
                  section={section}
                  // The linked ENTITY types' fields only. A relationship may also reach
                  // assets, but an asset row carries no entity fields, so a column on
                  // `bitrate` or `codec` could never show a value.
                  targetOptions={fieldOptionsForTypes(
                    capabilities,
                    entityCounterparts(counterparts)
                  )}
                  edgeOptions={edgeOptions}
                  findings={findings}
                  onSetProfile={onSetProfile}
                />
              ) : (
                <>
                  <FieldRowList
                    label={t('VIEW_BUILDER.INSPECTOR.TARGET_FIELDS_FIELD')}
                    options={targetOptions}
                    values={profile.targetFields ?? []}
                    onChange={(next) => onSetProfile(section.id, { targetFields: next })}
                    testId="inspector-profile-target-fields"
                  />
                  {targetOptions === null ? (
                    <Hint testId="inspector-profile-target-note">
                      {t('VIEW_BUILDER.INSPECTOR.TARGET_FIELDS_UNKNOWN')}
                    </Hint>
                  ) : null}

                  <EdgeFieldRows
                    values={profile.edgeFields ?? []}
                    options={edgeOptions}
                    onChange={(next) => onSetProfile(section.id, { edgeFields: next })}
                  />
                </>
              )}

              <SortControls
                sectionId={section.id}
                sort={profile.sort}
                onSetProfile={onSetProfile}
              />

              <NumberField
                label={t('VIEW_BUILDER.INSPECTOR.PAGE_SIZE_FIELD')}
                value={profile.pageSize}
                min={MIN_PAGE_SIZE}
                max={MAX_PAGE_SIZE_CONTRACT}
                onChange={(value) => onSetProfile(section.id, { pageSize: value })}
                testId="inspector-profile-page-size"
                provenanceValue={profile.pageSize}
              />
              <NumberField
                label={t('VIEW_BUILDER.INSPECTOR.PREVIEW_SIZE_FIELD')}
                value={profile.previewSize}
                min={MIN_PAGE_SIZE}
                /* `previewSize ≤ pageSize` is ENTITYVIEW-018 — blocking — and the server
                   substitutes the contract's 25 when `pageSize` is absent, so the ceiling
                   is the EFFECTIVE page size, not the contract maximum. */
                max={effectivePageSize}
                onChange={(value) => onSetProfile(section.id, { previewSize: value })}
                testId="inspector-profile-preview-size"
                provenanceValue={profile.previewSize}
              />
              <Hint testId="inspector-profile-size-note">
                {t('VIEW_BUILDER.INSPECTOR.PREVIEW_SIZE_HINT', {
                  preview: profile.previewSize ?? defaultPreviewSize(renderer),
                  page: effectivePageSize,
                })}
              </Hint>
            </>
          )}
        </>
      )}
    </Group>
  );
}

/**
 * The registry's preview default for the EFFECTIVE renderer.
 *
 * The design sets these per renderer — table 6 · cards 6 · list 8 · map-linked 6 — and
 * `relationshipPreviewSize` reads them through `previewKindOfListRenderer`, which maps
 * every non-list renderer onto the cards number. Naming the list's 8 for all four made the
 * hint state a default the renderer does not use on three of them.
 */
function defaultPreviewSize(renderer: string | undefined): number {
  if (renderer === undefined || renderer === 'list') return RELATIONSHIP_PREVIEW_DEFAULTS.list;
  if (renderer === 'chips') return RELATIONSHIP_PREVIEW_DEFAULTS.chips;
  if (renderer === 'tiles') return RELATIONSHIP_PREVIEW_DEFAULTS.tiles;
  if (renderer === 'map-linked-cards') return RELATIONSHIP_PREVIEW_DEFAULTS['map-linked-cards'];
  if (renderer === 'parts') return RELATIONSHIP_PREVIEW_DEFAULTS.parts;
  if (renderer === 'proposals') return RELATIONSHIP_PREVIEW_DEFAULTS.proposals;
  // `rendererOf` degrades table / timeline / sequence-strip to the list, and
  // `previewKindOfListRenderer` maps every non-list renderer to the cards number — which is
  // the same 6 for all of them, so no branch here can disagree with the runtime.
  return RELATIONSHIP_PREVIEW_DEFAULTS.cards;
}

/**
 * The second hop (`relationshipProfile.via`): a relationship type and an EXPLICIT direction.
 *
 * Direction is a select rather than a derivation because the first hop's counterpart may
 * legally sit at either end of the second contract — nothing on the page can decide it.
 * Choosing a type starts the hop reading outward; clearing the type removes the hop. The
 * note says the consequence an author would otherwise discover in a finding: once a hop is
 * set, the edge fields and counterpart types describe IT.
 */
function ViaControls({
  section,
  relationshipTypes,
  onSetProfile,
}: {
  section: ViewSectionDefinition;
  relationshipTypes: RelationshipTypeOption[];
  onSetProfile: (sectionId: string, patch: Record<string, unknown>) => void;
}) {
  const { t } = useI18n('entities');
  const via = section.relationshipProfile?.via;
  return (
    <div className="space-y-1.5" data-testid="inspector-profile-via">
      <SelectField
        label={t('VIEW_BUILDER.INSPECTOR.VIA_RELATIONSHIP_FIELD')}
        items={relationshipTypes.map((option) => ({
          id: option.id,
          label: option.displayName || option.id,
        }))}
        value={via?.relationshipType ?? null}
        onChange={(key) =>
          onSetProfile(section.id, {
            via: key ? { relationshipType: key, direction: via?.direction ?? 'outgoing' } : null,
          })
        }
        testId="inspector-profile-via-relationship"
        clearLabel={t('VIEW_BUILDER.INSPECTOR.VIA_CLEAR')}
      />
      {via ? (
        <>
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.VIA_DIRECTION_FIELD')}
            items={[
              { id: 'outgoing', label: t('VIEW_BUILDER.INSPECTOR.VIA_DIRECTION_OUTGOING') },
              { id: 'incoming', label: t('VIEW_BUILDER.INSPECTOR.VIA_DIRECTION_INCOMING') },
            ]}
            value={via.direction}
            onChange={(key) => {
              if (key === 'incoming' || key === 'outgoing') {
                onSetProfile(section.id, {
                  via: { relationshipType: via.relationshipType, direction: key },
                });
              }
            }}
            testId="inspector-profile-via-direction"
            clearable={false}
          />
          <Hint testId="inspector-profile-via-note">{t('VIEW_BUILDER.INSPECTOR.VIA_NOTE')}</Hint>
        </>
      ) : (
        <Hint testId="inspector-profile-via-unset">{t('VIEW_BUILDER.INSPECTOR.VIA_UNSET')}</Hint>
      )}
    </div>
  );
}

/**
 * The edge-metadata rows: a picker over the contract's declared edge fields when the
 * catalog lists them, free-text rows when it does not (see the module doc).
 */
function EdgeFieldRows({
  values,
  options,
  onChange,
  categoryHint = false,
}: {
  values: readonly string[];
  /** The declared edge fields, or `null` when the catalog does not say. */
  options: FieldOption[] | null;
  onChange: (next: string[]) => void;
  /** A map/timeline: say which edge field colours and which dates place the marks. */
  categoryHint?: boolean;
}) {
  const { t } = useI18n('entities');
  const category = categoryHint ? (
    <Hint testId="inspector-profile-edge-category-note">
      {t('VIEW_BUILDER.INSPECTOR.EDGE_FIELDS_CATEGORY_HINT')}
    </Hint>
  ) : null;
  if (options !== null) {
    return (
      <div className="space-y-1.5">
        <FieldRowList
          label={t('VIEW_BUILDER.INSPECTOR.EDGE_FIELDS_FIELD')}
          options={options}
          values={values}
          onChange={onChange}
          testId="inspector-profile-edge-fields"
        />
        {category}
      </div>
    );
  }
  return (
    <div className="space-y-1.5" data-testid="inspector-profile-edge-fields">
      <ControlLabel>{t('VIEW_BUILDER.INSPECTOR.EDGE_FIELDS_FIELD')}</ControlLabel>
      {values.map((field, index) => (
        /*
          Keyed by POSITION alone. Keying on the value too (`${index}-${field}`) changed the
          key on every keystroke, so React unmounted the input and remounted a fresh one
          after each character — the row lost focus and no name longer than one character
          could be typed into it. A row's identity here is its slot in the list, which is
          exactly what the index is.
        */
        <div key={index} className="flex items-center gap-1">
          <Input
            label={t('VIEW_BUILDER.INSPECTOR.EDGE_FIELD_ROW', { index: index + 1 })}
            value={field}
            onChange={(value: string) =>
              onChange(values.map((existing, i) => (i === index ? value : existing)))
            }
            data-testid={`inspector-profile-edge-field-${index}`}
          />
          <Button
            variant="ghost"
            onPress={() => onChange(values.filter((_, i) => i !== index))}
            aria-label={t('VIEW_BUILDER.INSPECTOR.ROW_REMOVE', {
              field: field || String(index + 1),
            })}
            data-testid={`inspector-profile-edge-remove-${index}`}
          >
            <span aria-hidden="true">{'\u2715'}</span>
          </Button>
        </div>
      ))}
      <Button
        variant="ghost"
        onPress={() => onChange([...values, ''])}
        data-testid="inspector-profile-edge-add"
      >
        {t('VIEW_BUILDER.INSPECTOR.ADD_EDGE_FIELD')}
      </Button>
      <Hint testId="inspector-profile-edge-note">
        {t('VIEW_BUILDER.INSPECTOR.EDGE_FIELDS_HINT')}
      </Hint>
      {category}
    </div>
  );
}

/**
 * The sort pair: a field from the two the section route accepts, and a direction once a
 * field is chosen. Shared by the list-shaped components and the two dual-source ones.
 */
function SortControls({
  sectionId,
  sort,
  onSetProfile,
}: {
  sectionId: string;
  sort: { field: string; direction?: 'asc' | 'desc' } | undefined;
  onSetProfile: (sectionId: string, patch: Record<string, unknown>) => void;
}) {
  const { t } = useI18n('entities');
  return (
    <>
      <SelectField
        label={t('VIEW_BUILDER.INSPECTOR.SORT_FIELD')}
        items={SECTION_SORT_FIELDS.map((field) => ({
          id: field,
          label: t(`VIEW_BUILDER.INSPECTOR.SORT_${field.toUpperCase()}`),
        }))}
        value={sort?.field ?? null}
        onChange={(key) =>
          onSetProfile(sectionId, {
            sort: key === null ? null : { field: key, direction: sort?.direction ?? 'asc' },
          })
        }
        testId="inspector-profile-sort-field"
      />
      {sort !== undefined ? (
        <SelectField
          label={t('VIEW_BUILDER.INSPECTOR.SORT_DIRECTION_FIELD')}
          items={[
            { id: 'asc', label: t('VIEW_BUILDER.INSPECTOR.SORT_ASC') },
            { id: 'desc', label: t('VIEW_BUILDER.INSPECTOR.SORT_DESC') },
          ]}
          value={sort.direction ?? 'asc'}
          onChange={(key) =>
            onSetProfile(sectionId, {
              sort: { field: sort.field, direction: key === 'desc' ? 'desc' : 'asc' },
            })
          }
          testId="inspector-profile-sort-direction"
          /* No clear: `direction` has a contract default of `asc` and the block only
             exists when a field is chosen, so "no direction" is not a state. */
          clearable={false}
        />
      ) : null}
    </>
  );
}

/**
 * An integer field that CLEARS on empty rather than storing 0.
 *
 * Absent means "the registry's default answers", which is a different document from an
 * authored number that happens to equal it — so the provenance tag beside it is honest
 * about which of the two the author is looking at.
 *
 * A parsed value BELOW `min` is refused rather than clamped up, because a digit below the
 * minimum is usually a prefix of a legal number rather than a value: clamping `0` to `1`
 * on the way to `10` rewrote the field mid-word. The maximum is clamped, because it is a
 * hard contract bound and a number above it is a finding, not a prefix.
 */
function NumberField({
  label,
  value,
  min,
  max,
  onChange,
  testId,
  provenanceValue,
}: {
  label: string;
  value: number | undefined;
  min: number;
  max: number;
  onChange: (value: number | null) => void;
  testId: string;
  provenanceValue: unknown;
}) {
  return (
    <div className="space-y-1">
      <Input
        label={label}
        value={value === undefined ? '' : String(value)}
        onChange={(next: string) => {
          const trimmed = next.trim();
          if (trimmed === '') return onChange(null);
          const parsed = Number.parseInt(trimmed, 10);
          if (!Number.isInteger(parsed) || parsed < min) return;
          onChange(Math.min(parsed, max));
        }}
        data-testid={testId}
      />
      <ProvenanceTag
        provenance={registryProvenance(provenanceValue)}
        testId={`${testId}-provenance`}
      />
    </div>
  );
}

function rendererKey(renderer: string): string {
  return renderer.toUpperCase().replace(/-/g, '_');
}

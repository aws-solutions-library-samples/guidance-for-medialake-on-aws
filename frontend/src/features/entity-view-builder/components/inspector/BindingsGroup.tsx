/**
 * Content bindings, per component — the form whose shape IS the component contract.
 *
 * ## Only what the component reads
 *
 * The server keeps a per-component binding table (`COMPONENT_CONTRACTS`) and warns
 * `ENTITYVIEW-029` for a key the component does not declare. This form is that table from
 * the other side: a `metadata-table` is offered a namespace and nothing else, a `map` is
 * offered fields narrowed to `geoPoint`, an asset section is offered an asset type. So the
 * unknown-key warning is not something an author can reach through the inspector — the
 * only route to it is a hand-edited or imported definition, which is exactly the case a
 * warning is for.
 *
 * ## Only fields the type actually has, and never an empty list that means "unknown"
 *
 * The vocabulary comes from the capabilities document's `resolvableTypes[type].keys`, which
 * is built from the same resolved field set the server validates against. `fieldOptionsFor`
 * returns `null` when the answer is not knowable and `[]` when the type genuinely
 * enumerates nothing, and this form renders those two differently — an empty picker that
 * means "not loaded" is how an author comes to delete a correct binding.
 *
 * Narrowing to a component's required types (`date`/`datetime`/`timerange` for a timeline,
 * `geoPoint` for a map) makes `ENTITYVIEW-022` unreachable from the picker. A rule the UI
 * cannot violate beats a rule the UI explains afterwards.
 *
 * ## What is deliberately NOT here
 *
 * - **`previewSize`/`pageSize` on an ASSET section.** The renderer reads
 *   `bindings.previewSize` and `bindings.pageSize`, but neither is declared in the
 *   component contract, so writing them would earn an `ENTITYVIEW-029` warning for keys
 *   the runtime genuinely uses. That contradiction is a contract gap, filed, not something
 *   to paper over by authoring a warned key.
 * - **`edgeFields` as a picker.** A relationship's edge metadata is resolved server-side
 *   from the relationship schema's compiled artifact and is exposed by no endpoint, so
 *   there is no vocabulary to offer. The rows are free text, and the server's
 *   `ENTITYVIEW-028` names a wrong one back into this pane.
 * - **`savedFilters`.** The renderer DOES read them — `savedFilterChips` builds the chip row
 *   and `ENTITYVIEW-023` validates each predicate field — but a chip is
 *   `{label, assetType?, predicate: {field, value?}}`, and the predicate FIELD vocabulary
 *   (the `ASSETPRED#v1` projection) is exposed by no API. A free-text predicate builder
 *   would let an author ship a chip that silently matches nothing, refused only at save. It
 *   is filed, and the group says so rather than leaving an author to wonder where the chips
 *   they can see on the page are configured.
 *
 * ## The asset type offers what the section can OPEN on
 *
 * The wire enum has nine members; `initialAssetTypeChip` resolves a pinned type through the
 * five fixed chips and falls back to `all` for anything else. So four of the nine validate
 * clean and do nothing. Same treatment as the degrading renderers: offer the four that
 * work, keep a stored outlier visible with a note that says what actually happens.
 */

import { useI18n } from '@/i18n';
import { Input } from '@/shared/components/ui/primitives';
import type { ViewSectionDefinition } from '@/features/entities/view-renderer';
import type { CapabilitiesDocument } from '@/shared/api/capabilities';
import type { RelationshipTypeOption } from '@/features/entities/api';
import {
  edgeFieldOptionsFor,
  MAX_TYPE_FIELDS,
  fieldOptionsFor,
  narrowToTypes,
  requiredFieldTypesFor,
} from '../../model/fieldCatalog';
import {
  ASSET_CHIP_TYPES,
  ASSET_SECTION_COMPONENTS,
  DIRECTION_COMPONENTS,
  FIELD_COMPONENTS,
  MAX_FACTS_SHOWN,
  NAMESPACE_COMPONENTS,
  NAMESPACE_FIELD_PICKER_COMPONENTS,
  SEGMENT_COMPONENTS,
  SEGMENT_FIELD_DEFAULTS,
  hasBindings,
  hasDualSources,
} from '../../model/componentCapabilities';
import { FieldPicker, FieldRowList, Group, Hint, SelectField } from './InspectorControls';

export interface BindingsGroupProps {
  section: ViewSectionDefinition;
  entityTypeId: string;
  capabilities: CapabilitiesDocument | undefined;
  namespaces: { namespace: string; displayName?: string }[] | null;
  relationshipTypes: RelationshipTypeOption[] | undefined;
  onSetBinding: (sectionId: string, key: string, value: string | string[] | null) => void;
}

export function BindingsGroup({
  section,
  entityTypeId,
  capabilities,
  namespaces,
  relationshipTypes,
  onSetBinding,
}: BindingsGroupProps) {
  const { t } = useI18n('entities');
  const component = section.component;
  if (!hasBindings(component)) return null;

  const all = fieldOptionsFor(capabilities, entityTypeId);
  const required = requiredFieldTypesFor(component);
  const options = all === null ? null : narrowToTypes(all, required);
  const bindings = section.bindings ?? {};
  const fields = asStringList(bindings.fields);
  const assetType = asString(bindings.assetType);
  // The edge fields of the contract the rows are (the second hop's when `via` is set), so the
  // range pickers offer what the links actually carry; `null` falls back to free text.
  const edgeOptions = SEGMENT_COMPONENTS.has(component)
    ? edgeFieldOptionsFor(
        relationshipTypes?.find(
          (option) =>
            option.id ===
            (section.relationshipProfile?.via?.relationshipType ??
              section.relationshipProfile?.relationshipType)
        )
      )
    : null;

  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.BINDINGS_GROUP')} testId="inspector-bindings-group">
      {NAMESPACE_COMPONENTS.has(component) ? (
        namespaces === null ? (
          <Hint testId="inspector-namespace-unknown">
            {t('VIEW_BUILDER.INSPECTOR.NAMESPACES_UNKNOWN')}
          </Hint>
        ) : (
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.NAMESPACE_FIELD')}
            items={namespaces.map((entry) => ({
              id: entry.namespace,
              label: entry.displayName || entry.namespace,
            }))}
            value={asString(bindings.namespace)}
            onChange={(key) => onSetBinding(section.id, 'namespace', key)}
            testId="inspector-binding-namespace"
          />
        )
      ) : null}

      {NAMESPACE_FIELD_PICKER_COMPONENTS.has(component) ? (
        <>
          <FieldRowList
            label={t('VIEW_BUILDER.INSPECTOR.SHOWN_FIELDS_FIELD')}
            options={options}
            values={fields}
            onChange={(next) => onSetBinding(section.id, 'fields', next)}
            testId="inspector-binding-shown-fields"
          />
          <Hint testId="inspector-binding-shown-fields-note">
            {t('VIEW_BUILDER.INSPECTOR.SHOWN_FIELDS_HINT')}
          </Hint>
        </>
      ) : null}

      {FIELD_COMPONENTS.has(component) ? (
        <>
          <FieldRowList
            label={
              // A map or a timeline has a SECOND source (a relationship, in the
              // "Related entities" group below), so its fields are named as the
              // page entity's OWN — the two are alternatives an author chooses between.
              hasDualSources(component)
                ? t('VIEW_BUILDER.INSPECTOR.OWN_FIELDS_FIELD')
                : t('VIEW_BUILDER.INSPECTOR.FIELDS_FIELD')
            }
            options={options}
            values={fields}
            onChange={(next) => onSetBinding(section.id, 'fields', next)}
            testId="inspector-binding-fields"
          />
          {hasDualSources(component) ? (
            <Hint testId="inspector-binding-own-fields-note">
              {component === 'map'
                ? t('VIEW_BUILDER.INSPECTOR.OWN_FIELDS_MAP_HINT')
                : t('VIEW_BUILDER.INSPECTOR.OWN_FIELDS_TIMELINE_HINT')}
            </Hint>
          ) : null}
          {required.length > 0 ? (
            <Hint testId="inspector-binding-fields-narrowed">
              {t('VIEW_BUILDER.INSPECTOR.FIELDS_NARROWED', { types: required.join(', ') })}
            </Hint>
          ) : null}
          {/*
            Narrowing keeps a field whose type the projection did not annotate, because
            dropping a bindable field over a missing annotation would be worse. That leaves one
            route to `ENTITYVIEW-022`: binding ONLY untyped fields, where the server resolves
            the real types and may refuse. Said here rather than discovered at save.
          */}
          {required.length > 0 && options !== null && bindsOnlyUntyped(fields, options) ? (
            <Hint testId="inspector-binding-fields-untyped">
              {t('VIEW_BUILDER.INSPECTOR.FIELDS_UNTYPED', { types: required.join(', ') })}
            </Hint>
          ) : null}
          {options !== null ? (
            <Hint testId="inspector-field-cap">
              {t('VIEW_BUILDER.INSPECTOR.FIELD_CAP', { max: MAX_TYPE_FIELDS })}
            </Hint>
          ) : null}
        </>
      ) : null}

      {component === 'facts-strip' ? (
        <Hint testId="inspector-facts-cap">
          {t('VIEW_BUILDER.INSPECTOR.FACTS_CAP', { max: MAX_FACTS_SHOWN })}
        </Hint>
      ) : null}

      {SEGMENT_COMPONENTS.has(component) ? (
        <>
          {(['startField', 'endField'] as const).map((key) => (
            <SegmentFieldControl
              key={key}
              bindingKey={key}
              value={asString(bindings[key])}
              options={edgeOptions}
              onSetBinding={(value) => onSetBinding(section.id, key, value)}
              label={t(
                key === 'startField'
                  ? 'VIEW_BUILDER.INSPECTOR.SEGMENT_START_FIELD'
                  : 'VIEW_BUILDER.INSPECTOR.SEGMENT_END_FIELD'
              )}
              defaultValue={SEGMENT_FIELD_DEFAULTS[key]}
            />
          ))}
          <Hint testId="inspector-segment-fields-note">
            {t('VIEW_BUILDER.INSPECTOR.SEGMENT_FIELDS_NOTE', {
              start: SEGMENT_FIELD_DEFAULTS.startField,
              end: SEGMENT_FIELD_DEFAULTS.endField,
            })}
          </Hint>
        </>
      ) : null}

      {ASSET_SECTION_COMPONENTS.has(component) ? (
        <>
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.ASSET_TYPE_FIELD')}
            items={[
              ...ASSET_CHIP_TYPES.map((type) => ({ id: type, label: type })),
              // A stored type with no fixed chip stays visible so the note beside it can
              // explain the value; it is never offered to an author who has not got it.
              ...(assetType !== null && !ASSET_CHIP_TYPES.includes(assetType)
                ? [{ id: assetType, label: assetType }]
                : []),
            ]}
            value={assetType}
            onChange={(key) => onSetBinding(section.id, 'assetType', key)}
            testId="inspector-binding-asset-type"
          />
          {assetType !== null && !ASSET_CHIP_TYPES.includes(assetType) ? (
            <Hint testId="inspector-asset-type-inert">
              {t('VIEW_BUILDER.INSPECTOR.ASSET_TYPE_INERT', { type: assetType })}
            </Hint>
          ) : (
            <Hint testId="inspector-asset-type-note">
              {assetType === null
                ? t('VIEW_BUILDER.INSPECTOR.ASSET_TYPE_ALL')
                : t('VIEW_BUILDER.INSPECTOR.ASSET_TYPE_PINNED', { type: assetType })}
            </Hint>
          )}
          {/*
            A readout, not a control — see the module doc. The count is the honest thing to
            say: the chips render on the page and are configured nowhere in this editor yet.
          */}
          <Hint testId="inspector-saved-filters-note">
            {Array.isArray(section.savedFilters) && section.savedFilters.length > 0
              ? t('VIEW_BUILDER.INSPECTOR.SAVED_FILTERS_PRESENT', {
                  count: section.savedFilters.length,
                })
              : t('VIEW_BUILDER.INSPECTOR.SAVED_FILTERS_NONE')}
          </Hint>
        </>
      ) : null}

      {DIRECTION_COMPONENTS.has(component) ? (
        <>
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.DIRECTION_FIELD')}
            items={[
              { id: 'outgoing', label: t('VIEW_BUILDER.INSPECTOR.DIRECTION_OUTGOING') },
              { id: 'incoming', label: t('VIEW_BUILDER.INSPECTOR.DIRECTION_INCOMING') },
            ]}
            value={asString(bindings.direction)}
            onChange={(key) => onSetBinding(section.id, 'direction', key)}
            testId="inspector-binding-direction"
          />
          {/*
            Unbound is not "no direction" — the renderer DERIVES it from the relationship's
            endpoints, and gets the common case right. So the hint says what happens when
            this is left alone rather than implying the section is unconfigured.
          */}
          <Hint testId="inspector-direction-derived">
            {asString(bindings.direction) === null
              ? t('VIEW_BUILDER.INSPECTOR.DIRECTION_DERIVED', {
                  direction: derivedDirection(section, relationshipTypes, entityTypeId, t),
                })
              : t('VIEW_BUILDER.INSPECTOR.DIRECTION_AUTHORED')}
          </Hint>
        </>
      ) : null}
    </Group>
  );
}

/**
 * One range-field binding of a segment bar: a picker over the declared edge fields when the
 * catalog lists them, free text otherwise (the same fallback the edge-field rows make).
 * Clearing it restores the default, which is what an absent binding means to the renderer.
 */
function SegmentFieldControl({
  bindingKey,
  value,
  options,
  onSetBinding,
  label,
  defaultValue,
}: {
  bindingKey: 'startField' | 'endField';
  value: string | null;
  options: ReturnType<typeof edgeFieldOptionsFor>;
  onSetBinding: (value: string | null) => void;
  label: string;
  defaultValue: string;
}) {
  if (options !== null && options.length > 0) {
    return (
      <FieldPicker
        label={label}
        options={options}
        value={value}
        onChange={onSetBinding}
        testId={`inspector-binding-${bindingKey}`}
      />
    );
  }
  return (
    <Input
      label={label}
      value={value ?? ''}
      placeholder={defaultValue}
      onChange={(next: string) => onSetBinding(next.trim() === '' ? null : next)}
      data-testid={`inspector-binding-${bindingKey}`}
    />
  );
}

/** A read-only echo of the renderer's own derivation, so the hint cannot claim more. */
function derivedDirection(
  section: ViewSectionDefinition,
  relationshipTypes: RelationshipTypeOption[] | undefined,
  entityTypeId: string,
  t: (key: string) => string
): string {
  const relationshipType = section.relationshipProfile?.relationshipType;
  const entry = relationshipTypes?.find((option) => option.id === relationshipType);
  if (entry && entityTypeId !== '') {
    const isSource = entry.sourceTypes.includes(entityTypeId);
    const isTarget = entry.targetTypes.includes(entityTypeId);
    if (isSource && !isTarget) return t('VIEW_BUILDER.INSPECTOR.DIRECTION_OUTGOING');
    if (isTarget && !isSource) return t('VIEW_BUILDER.INSPECTOR.DIRECTION_INCOMING');
  }
  return t('VIEW_BUILDER.INSPECTOR.DIRECTION_OUTGOING');
}

/**
 * Whether every bound field's declared type is UNKNOWN.
 *
 * The distinction that matters: one typed field is enough for `ENTITYVIEW-022`, which asks
 * for "at least one bound field" of the required type. So a mix is safe and an all-untyped
 * selection is the only reachable case.
 */
function bindsOnlyUntyped(
  fields: readonly string[],
  options: { name: string; type: string | null }[]
): boolean {
  if (fields.length === 0) return false;
  return fields.every((field) => options.find((option) => option.name === field)?.type == null);
}

function asString(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function asStringList(value: unknown): string[] {
  if (typeof value === 'string') return value === '' ? [] : [value];
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string' && item !== '');
}

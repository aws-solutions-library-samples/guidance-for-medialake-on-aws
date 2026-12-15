/**
 * The Style tab: design-system PRESETS, and only the presets something reads.
 *
 * ## What the contract offers, and what is actually offered here
 *
 * `style` is a closed object — that closed shape is the no-raw-CSS enforcement, since no property
 * in it can carry a raw CSS value. It declares four:
 *
 * | preset | offered? | why |
 * |---|---|---|
 * | `density` | **yes, where the RENDERER draws cards** | `compact` / `comfortable`, read by `densityOf` — which this story added, because before it the enum was validated and inert. `hierarchy-cards` always draws cards; `relationship-list` only reads it in its cards branch, so on the default `list` renderer the preset is still inert and the control is not offered. |
 * | `aspect` | **yes, on asset sections** | `assetAspectClass` maps the closed enum to literal Tailwind classes. Nothing else reads it, so offering it elsewhere would author a key with no effect. |
 * | `size` | **yes, on the map** | `compact` / `standard` / `hero`, read by `mapSizeOf`. The server reports it on any other component as inert configuration (ENTITYVIEW-012), so it is offered nowhere else. |
 * | `span` | **no — it lives in Layout** | Both `placement.span` and `style.span` exist and `layout.ts` resolves placement FIRST. The Layout group authors `placement.span`; writing both would resurrect a tiebreak that currently cannot matter. |
 *
 * ## `variant` was a fourth preset, and it is now gone from the contract
 *
 * The AC asks for "only design-system presets … validated at write, not just hidden".
 * `variant` failed that from both ends: the schema typed it as a free-form string whose
 * description claimed it was "validated against the registry at the semantic stage" — and
 * there was no such validation (the semantic validator contains no style rules at all) and
 * no such registry. Nothing in the renderer read it either.
 *
 * So a variant control would have been a text box with no vocabulary, no validation and no
 * effect. This story filed it rather than shipping the dead affordance; it was then removed
 * from the contract instead of given a registry, because a free-text member inside the
 * object whose closed shape IS the no-raw-styles enforcement was a hole in the invariant it
 * exists for. `backend/tests/entities/domain/test_contract_matches_its_readers.py` now
 * fails on any declared preset without a reader, so the next one cannot arrive inert.
 */

import { useI18n } from '@/i18n';
import {
  DEFAULT_ASSET_ASPECT,
  DEFAULT_MAP_SIZE,
  DEFAULT_SECTION_DENSITY,
  MAP_SIZE_PRESETS,
  type ViewMapSize,
  type ViewSectionDefinition,
} from '@/features/entities/view-renderer';
import type { ViewAspect } from '../../model/composition';
import {
  ASPECT_COMPONENTS,
  ASPECT_PRESETS,
  hasStylePresets,
  readsDensity,
  readsSize,
} from '../../model/componentCapabilities';
import { registryProvenance } from '../../model/provenance';
import { Group, Hint, ProvenanceTag, SelectField } from './InspectorControls';

/** The size presets' label keys — static, so a missing locale entry is a parity failure. */
const SIZE_LABEL_KEYS: Readonly<Record<ViewMapSize, string>> = {
  compact: 'VIEW_BUILDER.INSPECTOR.SIZE_COMPACT',
  standard: 'VIEW_BUILDER.INSPECTOR.SIZE_STANDARD',
  hero: 'VIEW_BUILDER.INSPECTOR.SIZE_HERO',
};

export interface StyleGroupProps {
  section: ViewSectionDefinition;
  onSetStyle: (
    sectionId: string,
    patch: {
      density?: 'compact' | 'comfortable' | null;
      aspect?: ViewAspect | null;
      size?: ViewMapSize | null;
    }
  ) => void;
}

export function StyleGroup({ section, onSetStyle }: StyleGroupProps) {
  const { t } = useI18n('entities');
  const component = section.component;
  const style = section.style;
  const renderer = section.relationshipProfile?.renderer;
  const density = readsDensity(component, renderer);

  if (!hasStylePresets(component, renderer)) {
    return (
      <Group title={t('VIEW_BUILDER.INSPECTOR.STYLE_GROUP')}>
        {/*
          Said out loud rather than shown as disabled controls. A greyed density select on a
          timeline would imply the preset exists for it and is merely unavailable, which is
          not true: nothing on a timeline reads one.
        */}
        <Hint testId="inspector-style-none">{t('VIEW_BUILDER.INSPECTOR.STYLE_NONE')}</Hint>
        {/*
          A `relationship-list` on the list renderer is the one case where the preset is
          reachable — by changing the renderer — so it gets told how instead of just being
          told no.
        */}
        {component === 'relationship-list' ? (
          <Hint testId="inspector-style-density-needs-cards">
            {t('VIEW_BUILDER.INSPECTOR.DENSITY_NEEDS_CARDS')}
          </Hint>
        ) : null}
      </Group>
    );
  }

  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.STYLE_GROUP')}>
      {density ? (
        <div className="space-y-1">
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.DENSITY_FIELD')}
            items={[
              { id: 'compact', label: t('VIEW_BUILDER.INSPECTOR.DENSITY_COMPACT') },
              { id: 'comfortable', label: t('VIEW_BUILDER.INSPECTOR.DENSITY_COMFORTABLE') },
            ]}
            value={style?.density ?? null}
            onChange={(key) =>
              onSetStyle(section.id, {
                density: key === null ? null : key === 'comfortable' ? 'comfortable' : 'compact',
              })
            }
            testId="inspector-style-density"
          />
          <ProvenanceTag
            provenance={registryProvenance(style?.density)}
            testId="inspector-style-density-provenance"
          />
          {style?.density === undefined ? (
            <Hint testId="inspector-style-density-default">
              {t('VIEW_BUILDER.INSPECTOR.DENSITY_DEFAULT', { density: DEFAULT_SECTION_DENSITY })}
            </Hint>
          ) : null}
        </div>
      ) : null}

      {ASPECT_COMPONENTS.has(component) ? (
        <div className="space-y-1">
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.ASPECT_FIELD')}
            items={ASPECT_PRESETS.map((aspect) => ({ id: aspect, label: aspect }))}
            value={style?.aspect ?? null}
            onChange={(key) =>
              onSetStyle(section.id, { aspect: key === null ? null : (key as ViewAspect) })
            }
            testId="inspector-style-aspect"
          />
          <ProvenanceTag
            provenance={registryProvenance(style?.aspect)}
            testId="inspector-style-aspect-provenance"
          />
          {style?.aspect === undefined ? (
            <Hint testId="inspector-style-aspect-default">
              {t('VIEW_BUILDER.INSPECTOR.ASPECT_DEFAULT', { aspect: DEFAULT_ASSET_ASPECT })}
            </Hint>
          ) : null}
        </div>
      ) : null}

      {readsSize(component) ? (
        // The map's box preset — a CLOSED choice with
        // localized names, never a raw height: the closed style block is FR-25's
        // enforcement, and the renderer maps each preset to a literal class.
        <div className="space-y-1">
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.SIZE_FIELD')}
            items={MAP_SIZE_PRESETS.map((size) => ({ id: size, label: t(SIZE_LABEL_KEYS[size]) }))}
            value={style?.size ?? null}
            onChange={(key) =>
              onSetStyle(section.id, {
                size:
                  key === 'compact' || key === 'standard' || key === 'hero'
                    ? (key as ViewMapSize)
                    : null,
              })
            }
            testId="inspector-style-size"
          />
          <ProvenanceTag
            provenance={registryProvenance(style?.size)}
            testId="inspector-style-size-provenance"
          />
          {style?.size === undefined ? (
            <Hint testId="inspector-style-size-default">
              {t('VIEW_BUILDER.INSPECTOR.SIZE_DEFAULT', {
                size: t(SIZE_LABEL_KEYS[DEFAULT_MAP_SIZE]),
              })}
            </Hint>
          ) : null}
        </div>
      ) : null}

      {/* Where `span` actually lives, so the Style tab does not look like it forgot it. */}
      <Hint testId="inspector-style-span-note">{t('VIEW_BUILDER.INSPECTOR.SPAN_IN_LAYOUT')}</Hint>
    </Group>
  );
}

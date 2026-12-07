/**
 * The header scope: identity bindings, badge rows, and the two flags.
 *
 * ## This is where the provenance tags earn their place
 *
 * The runtime resolves the header's identity roles through a ladder — the definition's
 * binding, then the entity type's Presentation Block, then a designed fallback. So an
 * unbound title is not an unconfigured title: the page already shows the type's
 * `titleField`, chosen once in the Schema Builder for every surface that names the type.
 *
 * A binding picker that showed "nothing selected" would therefore be lying twice: it would
 * imply the page shows nothing, and it would hide that binding here OVERRIDES a type-wide
 * decision. The `presentation` tag says both, and it disappears the moment the author binds
 * — which is the AC's "overriding replaces the tag", for free, because that is what the
 * ladder does.
 *
 * ## Badges and subtitles are ORDERED rows
 *
 * `subtitleBindings` compose in order and `badgeBindings` render in order, so they are
 * lists with move controls, not sets. Each row removes itself; the picker only offers
 * fields not already used, so a duplicate row — which would render the same value twice —
 * is unreachable.
 */

import { useI18n } from '@/i18n';
import { Switch } from '@/shared/components/ui/primitives';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import type { CapabilitiesDocument } from '@/shared/api/capabilities';
import { fieldOptionsFor } from '../../model/fieldCatalog';
import {
  headerProvenance,
  presentationFieldFor,
  type PresentationBlock,
} from '../../model/provenance';
import { ASPECT_PRESETS } from '../../model/componentCapabilities';
import {
  FieldPicker,
  FieldRowList,
  Group,
  Hint,
  ProvenanceTag,
  SelectField,
} from './InspectorControls';
import { MEDIA_SIZE_PRESETS, type ViewAspect, type ViewMediaSize } from '../../model/composition';

export interface HeaderSettingsProps {
  body: ViewDefinitionBody;
  entityTypeId: string;
  capabilities: CapabilitiesDocument | undefined;
  presentation: PresentationBlock | null | undefined;
  onSetHeaderBinding: (key: 'titleBinding' | 'thumbnailBinding', field: string | null) => void;
  onSetHeaderList: (key: 'subtitleBindings' | 'badgeBindings', fields: string[]) => void;
  onSetHeaderAspect: (aspect: ViewAspect | null) => void;
  onSetHeaderMediaSize: (mediaSize: ViewMediaSize | null) => void;
  onSetHeaderFlag: (key: 'keyArt' | 'breadcrumb', enabled: boolean) => void;
}

export function HeaderSettings({
  body,
  entityTypeId,
  capabilities,
  presentation,
  onSetHeaderBinding,
  onSetHeaderList,
  onSetHeaderAspect,
  onSetHeaderMediaSize,
  onSetHeaderFlag,
}: HeaderSettingsProps) {
  const { t } = useI18n('entities');
  const header = body.header ?? {};
  const options = fieldOptionsFor(capabilities, entityTypeId);

  return (
    <>
      <Group title={t('VIEW_BUILDER.INSPECTOR.IDENTITY_GROUP')}>
        <FieldPicker
          label={t('VIEW_BUILDER.INSPECTOR.TITLE_BINDING_FIELD')}
          options={options}
          value={header.titleBinding ?? null}
          onChange={(field) => onSetHeaderBinding('titleBinding', field)}
          testId="inspector-header-title"
        />
        <ProvenanceTag
          provenance={headerProvenance(body, 'title', presentation)}
          field={presentationFieldFor('title', presentation)}
          testId="inspector-header-title-provenance"
        />
        {headerProvenance(body, 'title', presentation) === 'none' ? (
          <Hint testId="inspector-header-title-fallback">
            {t('VIEW_BUILDER.INSPECTOR.TITLE_FALLBACK')}
          </Hint>
        ) : null}

        <FieldRowList
          label={t('VIEW_BUILDER.INSPECTOR.SUBTITLE_BINDINGS_FIELD')}
          options={options}
          values={header.subtitleBindings ?? []}
          onChange={(fields) => onSetHeaderList('subtitleBindings', fields)}
          testId="inspector-header-subtitles"
        />
        <ProvenanceTag
          provenance={headerProvenance(body, 'subtitle', presentation)}
          field={presentationFieldFor('subtitle', presentation)}
          testId="inspector-header-subtitle-provenance"
        />

        <FieldPicker
          label={t('VIEW_BUILDER.INSPECTOR.THUMBNAIL_BINDING_FIELD')}
          options={options}
          value={header.thumbnailBinding ?? null}
          onChange={(field) => onSetHeaderBinding('thumbnailBinding', field)}
          testId="inspector-header-thumbnail"
        />
        <ProvenanceTag
          provenance={headerProvenance(body, 'thumbnail', presentation)}
          field={presentationFieldFor('thumbnail', presentation)}
          testId="inspector-header-thumbnail-provenance"
        />
        {/*
          The thumbnail ladder does not end at the Block — it falls through to the entity's
          OWN `thumbnail` and then to a monogram, so the identity image always renders. Left
          silent, an unbound thumbnail with no Block pointer read as "no image", which is the
          one thing it never means.
        */}
        {headerProvenance(body, 'thumbnail', presentation) === 'none' ? (
          <Hint testId="inspector-header-thumbnail-fallback">
            {t('VIEW_BUILDER.INSPECTOR.THUMBNAIL_FALLBACK')}
          </Hint>
        ) : null}

        <FieldRowList
          label={t('VIEW_BUILDER.INSPECTOR.BADGE_BINDINGS_FIELD')}
          options={options}
          values={header.badgeBindings ?? []}
          onChange={(fields) => onSetHeaderList('badgeBindings', fields)}
          testId="inspector-header-badges"
        />
        <Hint testId="inspector-header-badges-note">
          {t('VIEW_BUILDER.INSPECTOR.BADGE_BINDINGS_HINT')}
        </Hint>
      </Group>

      <Group title={t('VIEW_BUILDER.INSPECTOR.HEADER_STYLE_GROUP')}>
        <SelectField
          label={t('VIEW_BUILDER.INSPECTOR.ASPECT_FIELD')}
          items={ASPECT_PRESETS.map((aspect) => ({ id: aspect, label: aspect }))}
          value={header.aspect ?? null}
          onChange={(key) => onSetHeaderAspect(key === null ? null : (key as ViewAspect))}
          testId="inspector-header-aspect"
        />
        {/*
          `header.mediaSize` is read by the STACKED header only — the rail's 300px column is
          fixed by design — so the control is offered on that arrangement alone. Offering it
          on a rail view would be a live-looking select that does nothing.
        */}
        {body.arrangement === 'stacked' ? (
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.MEDIA_SIZE_FIELD')}
            items={MEDIA_SIZE_PRESETS.map((size) => ({
              id: size,
              label: t(`VIEW_BUILDER.MEDIA_SIZE.${size.toUpperCase()}`),
            }))}
            value={header.mediaSize ?? null}
            onChange={(key) => onSetHeaderMediaSize(key === null ? null : (key as ViewMediaSize))}
            testId="inspector-header-media-size"
          />
        ) : null}
        {/*
          The identity image ALWAYS renders — a monogram when no thumbnail resolves. This
          toggle is the author half of the two-key rule that gates the "change key art"
          affordance, so the copy says that rather than implying it turns the image on.
        */}
        <Switch
          isSelected={header.keyArt === true}
          onChange={(isSelected: boolean) => onSetHeaderFlag('keyArt', isSelected)}
          data-testid="inspector-header-key-art"
        >
          {t('VIEW_BUILDER.INSPECTOR.KEY_ART')}
        </Switch>
        <Hint testId="inspector-header-key-art-note">
          {t('VIEW_BUILDER.INSPECTOR.KEY_ART_HINT')}
        </Hint>
        <Switch
          isSelected={header.breadcrumb !== false}
          onChange={(isSelected: boolean) => onSetHeaderFlag('breadcrumb', isSelected)}
          data-testid="inspector-header-breadcrumb"
        >
          {t('VIEW_BUILDER.INSPECTOR.BREADCRUMB')}
        </Switch>
      </Group>
    </>
  );
}

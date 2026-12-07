/**
 * The canvas tool row's two preview selects: which entity, and which definition.
 *
 * ## The sample picker offers real entities, ranked by how much they would DRAW
 *
 * The preview bans fabricated data, so the list is the tenant's own entities. That turns the
 * picker's job into selection rather than generation: on a type with two hundred entities,
 * most would preview as a page of designed empty states, and an author checking a
 * relationship section against one of those learns nothing about their layout.
 *
 * So each option carries its density — edges, governed namespaces, key art — and the list
 * is ordered densest first. That is the "dense-data affordance": not a warning about
 * dense entities, but a route TO one.
 *
 * The numbers shown are the ones that are real. `assetCount` rides on every list row and is
 * always zero — nothing in the backend ever increments it — so it is absent here rather
 * than rendered as a confident "0 assets" beside every name. See `model/preview.ts`.
 *
 * ## Preview-as is two options only when there are two
 *
 * A view that has never been published has no published version to compare against, so the
 * option is not offered and the reason is said. Offering it would offer a blank page.
 */

import { useI18n } from '@/i18n';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import type { PreviewAs, SampleOption } from '../model/preview';

export interface PreviewControlsProps {
  previewAs: PreviewAs;
  /** `false` when the view has never been published. */
  canPreviewPublished: boolean;
  onPreviewAsChange: (previewAs: PreviewAs) => void;
  options: SampleOption[];
  /** The resolved sample — the author's choice, or the densest candidate. */
  sample: SampleOption | null;
  samplesPending: boolean;
  onSampleChange: (entityId: string) => void;
}

export function PreviewControls({
  previewAs,
  canPreviewPublished,
  onPreviewAsChange,
  options,
  sample,
  samplesPending,
  onSampleChange,
}: PreviewControlsProps) {
  const { t } = useI18n('entities');

  return (
    <div className="flex items-center gap-2" data-testid="preview-controls">
      <div className="w-[190px]" data-testid="preview-sample-select">
        {samplesPending ? (
          <p className="text-micro-1 text-ev-micro-muted" data-testid="preview-samples-pending">
            {t('VIEW_BUILDER.PREVIEW.SAMPLES_PENDING')}
          </p>
        ) : options.length === 0 ? (
          /*
            No entities of this type. Not an error and not a disabled select: the preview
            still draws the full structure, so the honest thing is to say what is missing
            and let the author look at the composition.
          */
          <p className="text-micro-1 text-ev-micro-muted" data-testid="preview-no-samples">
            {t('VIEW_BUILDER.PREVIEW.NO_ENTITIES')}
          </p>
        ) : (
          <Select
            label={t('VIEW_BUILDER.PREVIEW.SAMPLE_FIELD')}
            items={options.map((option) => toItem(option, t))}
            selectedKey={sample?.entity.id ?? null}
            onSelectionChange={(key) => onSampleChange(String(key))}
          >
            {(item: { id: string; label: string }) => (
              <SelectItem id={item.id}>{item.label}</SelectItem>
            )}
          </Select>
        )}
      </div>

      <div className="w-[150px]" data-testid="preview-as-select">
        {canPreviewPublished ? (
          <Select
            label={t('VIEW_BUILDER.PREVIEW.AS_FIELD')}
            items={[
              { id: 'draft', label: t('VIEW_BUILDER.PREVIEW.AS_DRAFT') },
              { id: 'published', label: t('VIEW_BUILDER.PREVIEW.AS_PUBLISHED') },
            ]}
            selectedKey={previewAs}
            onSelectionChange={(key) =>
              onPreviewAsChange(key === 'published' ? 'published' : 'draft')
            }
          >
            {(item: { id: string; label: string }) => (
              <SelectItem id={item.id}>{item.label}</SelectItem>
            )}
          </Select>
        ) : (
          <p className="text-micro-1 text-ev-micro-muted" data-testid="preview-no-published">
            {t('VIEW_BUILDER.PREVIEW.NEVER_PUBLISHED_SHORT')}
          </p>
        )}
      </div>
    </div>
  );
}

/**
 * One option's label: the name, then what it would actually fill.
 *
 * The density rides in the LABEL because `Select` renders one string per item. WORDS, not
 * glyphs: an option's label IS its accessible name, and a row reading "Ada Lovelace · 12 ↔
 * 3 ▤" announces as punctuation. A review found the same class of mistake in
 * translated copy and moved every glyph to an `aria-hidden` span — a listbox item has no
 * such span to move it to, so the counts are said instead.
 *
 * Nothing is shown for a zero: "0 links" on every option in a sparse tenant is noise, and
 * the absence already reads as "nothing to see here" when its neighbours carry numbers.
 */
function toItem(
  option: SampleOption,
  t: (key: string, vars?: Record<string, unknown>) => string
): { id: string; label: string } {
  const { entity, density } = option;
  const parts: string[] = [];
  if (density.relationships > 0) {
    parts.push(t('VIEW_BUILDER.PREVIEW.SAMPLE_LINKS', { count: density.relationships }));
  }
  if (density.metadataNamespaces > 0) {
    parts.push(t('VIEW_BUILDER.PREVIEW.SAMPLE_NAMESPACES', { count: density.metadataNamespaces }));
  }
  if (density.hasThumbnail) parts.push(t('VIEW_BUILDER.PREVIEW.SAMPLE_KEY_ART'));
  const name = entity.name || entity.id;
  return {
    id: entity.id,
    label:
      parts.length > 0
        ? t('VIEW_BUILDER.PREVIEW.SAMPLE_OPTION', { name, detail: parts.join(', ') })
        : name,
  };
}

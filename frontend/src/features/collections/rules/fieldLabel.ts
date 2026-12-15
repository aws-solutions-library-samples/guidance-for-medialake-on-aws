/**
 * A readable name for a rule field. The catalog names a field by its index path (`asset_type`,
 * `metadata.technical.video.width`); a person reads "Media type". Fields with a translated name
 * use it; any other is spelled out from its path, so no raw id reaches the screen.
 */

const TRANSLATED = new Set([
  'asset_id',
  'asset_type',
  'title',
  'tags',
  'description',
  'status',
  'format',
  'created_at',
  'updated_at',
  'created_by',
  'connector_id',
  'compliance_status',
  'storage_tier',
  'hold_count',
  'group_key',
  'purposes',
  'projects',
  'entity_ids',
  'entity_names',
  'entity_types',
  'rendition_count',
  'rendition_formats',
  'rendition_codecs',
  'audio_dialogue',
  'live_state',
  'lifecycle_at',
  'entity_type_id',
  'name',
  'aliases',
  'confidence',
  'asset_count',
  'entity_id',
]);

type Translate = (key: string) => string;

const humanise = (fieldId: string): string => {
  const words = fieldId.replace(/[._]+/g, ' ').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

export function fieldLabel(fieldId: string, t: Translate): string {
  if (!TRANSLATED.has(fieldId)) return humanise(fieldId);
  const key = `SMART.FIELD_NAME.${fieldId.toUpperCase()}`;
  const label = t(key);
  // i18next returns the key itself when it is missing: never show that.
  return label && label !== key && !label.endsWith(key) ? label : humanise(fieldId);
}

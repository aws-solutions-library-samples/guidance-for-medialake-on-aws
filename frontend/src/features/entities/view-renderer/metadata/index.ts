/**
 * The metadata sections — the first two of the twelve registry keys to
 * stop being `SectionStub`.
 */

export { MetadataCard } from './MetadataCard';
export { MetadataTableSection } from './MetadataTableSection';
export { FieldGroupSection } from './FieldGroupSection';
export { EditableField } from './EditableField';
export type { FieldSaveOutcome } from './EditableField';
export { EntityVersionHistoryPanel } from './EntityVersionHistoryPanel';
export type { EntityVersionHistoryPanelProps } from './EntityVersionHistoryPanel';
export { EntityAssetPickerPanel } from './EntityAssetPickerPanel';
export type { EntityAssetPickerPanelProps } from './EntityAssetPickerPanel';
export { useNamespaceFieldWriter } from './useNamespaceFieldWriter';
export type {
  NamespaceFieldWriter,
  NamespaceWriteContext,
  NamespaceWriteOutcome,
} from './useNamespaceFieldWriter';
export {
  VISIBLE_FIELDS,
  activeVersionOf,
  candidateVersionOf,
  displayedVersion,
  fieldsBinding,
  isFieldEditAffordanceOffered,
  isGateHeldCandidate,
  isInlineEditingEnabled,
  keyArtWriteField,
  keyArtWriteTarget,
  fieldGroupNamespace,
  looseFieldValue,
  looseMetadataFields,
  namespaceBinding,
  namespaceValues,
  provenanceOf,
  sectionFieldEntries,
  shortRunRef,
  versionAuthorLabel,
  versionCountOf,
  versionsNewestFirst,
  withOverflow,
} from './metadataSectionModel';
export type {
  KeyArtWriteTarget,
  MetadataFieldEntry,
  MetadataProvenanceLine,
} from './metadataSectionModel';

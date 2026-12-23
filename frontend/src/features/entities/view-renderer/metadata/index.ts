/**
 * The metadata sections — the first two of the twelve registry keys to
 * stop being `SectionStub`.
 */

export { MetadataCard } from './MetadataCard';
export { MetadataTableSection } from './MetadataTableSection';
export { FieldGroupSection } from './FieldGroupSection';
export { FactsStripSection } from './FactsStripSection';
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
  MAX_FACTS,
  activeVersionOf,
  candidateVersionOf,
  displayedVersion,
  factsOf,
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
  splitTableEntries,
} from './metadataSectionModel';
export type {
  Fact,
  KeyArtWriteTarget,
  MetadataFieldEntry,
  MetadataProvenanceLine,
} from './metadataSectionModel';

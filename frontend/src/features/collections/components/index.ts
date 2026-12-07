/**
 * Collections UI — the dialogs that turn the API surface into usable capability.
 *
 * Every one is wired to a real mutation; see each file for the API behaviours
 * that shaped it (cascade refusal, not-evaluated rules, what sharing never
 * grants).
 */

export { CollectionFormDialog } from './CollectionFormDialog';
export type { CollectionFormDialogProps, MembershipType } from './CollectionFormDialog';

export { DeleteCollectionDialog } from './DeleteCollectionDialog';
export type { DeleteCollectionDialogProps } from './DeleteCollectionDialog';

export { ShareCollectionDialog } from './ShareCollectionDialog';
export type { ShareCollectionDialogProps } from './ShareCollectionDialog';

export { CollectionRulesDialog } from './CollectionRulesDialog';
export type { CollectionRulesDialogProps } from './CollectionRulesDialog';

export { MoveCollectionDialog } from './MoveCollectionDialog';
export type { MoveCollectionDialogProps } from './MoveCollectionDialog';

export { PrincipalPicker } from './PrincipalPicker';
export type { PrincipalPickerProps, PrincipalSelection, PrincipalType } from './PrincipalPicker';

export { CoverArtPicker } from './CoverArtPicker';
export { COVER_COLORS } from './cover-art';
export type { CoverArtPickerProps } from './CoverArtPicker';

export { MetadataEditor } from './MetadataEditor';
export type { MetadataEditorProps } from './MetadataEditor';
export { pairsFromRecord, recordFromPairs } from './metadata-pairs';
export type { MetadataPair } from './metadata-pairs';

export { CollectionToolbar } from './CollectionToolbar';
export type { CollectionToolbarProps } from './CollectionToolbar';

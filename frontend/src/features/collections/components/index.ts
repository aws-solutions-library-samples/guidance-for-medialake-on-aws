/**
 * Collections UI — the dialogs that turn the API surface into usable capability.
 *
 * Every one is wired to a real mutation; see each file for the API behaviours
 * that shaped it (cascade refusal, not-evaluated rules, what sharing never
 * grants).
 */

export { CollectionFormDialog } from './CollectionFormDialog';
export type { CollectionFormDialogProps } from './CollectionFormDialog';

export { DeleteCollectionDialog } from './DeleteCollectionDialog';
export type { DeleteCollectionDialogProps } from './DeleteCollectionDialog';

export { ShareCollectionDialog } from '../sharing';
export type { ShareCollectionDialogProps } from '../sharing';

export { CollectionRulesDialog } from '../rules';
export type { CollectionRulesDialogProps } from '../rules';

export { MoveCollectionDialog } from './MoveCollectionDialog';
export type { MoveCollectionDialogProps } from './MoveCollectionDialog';

export { PrincipalPicker } from './PrincipalPicker';
export type { PrincipalPickerProps, PrincipalSelection, PrincipalType } from './PrincipalPicker';

export { CollectionToolbar } from './CollectionToolbar';
export type { CollectionToolbarProps } from './CollectionToolbar';

/**
 * Form state of the type editor, and its conversion to and from the wire shapes. Pure, so the
 * rules (slot limit, id slugs, comma lists) are tested without rendering.
 */

import {
  ACTION_SLOTS,
  MAX_ACTIONS_PER_SLOT,
  type ActionSlot,
  type CollectionType,
  type CreateCollectionTypeInput,
  type ItemKind,
  type TypeAction,
  type UpdateCollectionTypeInput,
} from '../../types';

export const ITEM_KINDS: readonly ItemKind[] = ['asset', 'asset_segment', 'entity'];

/** Same shape the API enforces for an action id and an icon name. */
export const SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,63}$/;
export const PERMISSION_PATTERN = /^[a-z][a-z0-9.-]{0,63}:[a-z][a-z0-9-]{0,63}$/;
export const TYPE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/;
export const MAX_TYPE_ID_LENGTH = 128;
export const MAX_TYPE_NAME_LENGTH = 255;

export type ActionTargetKind = 'pipeline' | 'link';

/** One action row as edited. `rowId` keeps React keys stable while rows move. */
export interface ActionDraft {
  rowId: string;
  id: string;
  label: string;
  icon: string;
  requires: string;
  targetKind: ActionTargetKind;
  pipelineId: string;
  input: 'collection' | 'items';
  route: string;
}

export type ActionDrafts = Record<ActionSlot, ActionDraft[]>;

export interface TypeFormState {
  typeId: string;
  name: string;
  description: string;
  icon: string;
  color: string;
  allowedItemKinds: ItemKind[];
  /** Comma separated, lower case, for example `audio, video`. */
  allowedMediaTypes: string;
  noDuplicateAssets: boolean;
  blockNamespace: string;
  blockMajor: number | null;
  actions: ActionDrafts;
}

let rowCounter = 0;
export const newRowId = (): string => `row-${++rowCounter}`;

export function emptyActions(): ActionDrafts {
  return { toolbar: [], itemMenu: [], bulkBar: [] };
}

export function newActionDraft(): ActionDraft {
  return {
    rowId: newRowId(),
    id: '',
    label: '',
    icon: '',
    requires: 'collections:read',
    targetKind: 'pipeline',
    pipelineId: '',
    input: 'collection',
    route: '',
  };
}

export function emptyForm(): TypeFormState {
  return {
    typeId: '',
    name: '',
    description: '',
    icon: '',
    color: '',
    allowedItemKinds: [],
    allowedMediaTypes: '',
    noDuplicateAssets: false,
    blockNamespace: '',
    blockMajor: null,
    actions: emptyActions(),
  };
}

function draftOf(action: TypeAction): ActionDraft {
  const draft = newActionDraft();
  draft.id = action.id;
  // A label key is shown as itself: the editor writes plain labels, and a key stays editable.
  draft.label = action.label ?? action.labelKey ?? '';
  draft.icon = action.icon ?? '';
  draft.requires = action.requires;
  if (action.target.kind === 'pipeline') {
    draft.targetKind = 'pipeline';
    draft.pipelineId = action.target.pipelineId;
    draft.input = action.target.input;
  } else {
    draft.targetKind = 'link';
    draft.route = action.target.route;
  }
  return draft;
}

export function formFromType(type: CollectionType): TypeFormState {
  const actions = emptyActions();
  for (const slot of ACTION_SLOTS) actions[slot] = (type.actions?.[slot] ?? []).map(draftOf);
  return {
    typeId: type.typeId,
    name: type.name,
    description: type.description ?? '',
    icon: type.icon ?? '',
    color: type.color ?? '',
    allowedItemKinds: [...(type.allowedItemKinds ?? [])],
    allowedMediaTypes: (type.allowedMediaTypes ?? []).join(', '),
    noDuplicateAssets: type.noDuplicateAssets,
    blockNamespace: type.block?.namespace ?? '',
    blockMajor: type.block?.major ?? null,
    actions,
  };
}

export function parseMediaTypes(text: string): string[] {
  return text
    .split(',')
    .map((entry) => entry.trim().toLowerCase())
    .filter((entry) => entry !== '');
}

export function actionOf(draft: ActionDraft): TypeAction {
  const action: TypeAction = {
    id: draft.id.trim(),
    label: draft.label.trim(),
    requires: draft.requires.trim(),
    target:
      draft.targetKind === 'pipeline'
        ? { kind: 'pipeline', pipelineId: draft.pipelineId, input: draft.input }
        : { kind: 'link', route: draft.route.trim() },
  };
  if (draft.icon.trim()) action.icon = draft.icon.trim();
  return action;
}

function sharedFields(form: TypeFormState) {
  const block =
    form.blockNamespace && form.blockMajor
      ? { namespace: form.blockNamespace, major: form.blockMajor }
      : undefined;
  return {
    name: form.name.trim(),
    description: form.description.trim(),
    icon: form.icon.trim() || undefined,
    color: form.color.trim() || undefined,
    allowedItemKinds: form.allowedItemKinds,
    allowedMediaTypes: parseMediaTypes(form.allowedMediaTypes),
    noDuplicateAssets: form.noDuplicateAssets,
    block,
    actions: {
      toolbar: form.actions.toolbar.map(actionOf),
      itemMenu: form.actions.itemMenu.map(actionOf),
      bulkBar: form.actions.bulkBar.map(actionOf),
    },
  };
}

export function toCreateInput(form: TypeFormState): CreateCollectionTypeInput {
  return { typeId: form.typeId.trim(), ...sharedFields(form) };
}

/**
 * An update sends everything the form owns, with the block as `null` when it was removed:
 * the API drops a field that is simply absent, so removal has to be explicit.
 */
export function toUpdateInput(
  form: TypeFormState,
  expectedVersion: number
): UpdateCollectionTypeInput {
  const fields = sharedFields(form);
  return {
    expectedVersion,
    ...fields,
    block: fields.block ?? (null as unknown as undefined),
  };
}

export type FormProblem =
  'TYPE_ID_REQUIRED' | 'TYPE_ID_INVALID' | 'NAME_REQUIRED' | 'NAME_TOO_LONG' | 'BLOCK_INCOMPLETE';

export interface ActionProblem {
  slot: ActionSlot;
  rowId: string;
  field: 'id' | 'id_duplicate' | 'label' | 'icon' | 'requires' | 'pipeline' | 'route';
}

export interface FormValidation {
  problems: FormProblem[];
  actionProblems: ActionProblem[];
  isValid: boolean;
}

export function validateForm(form: TypeFormState, mode: 'create' | 'edit'): FormValidation {
  const problems: FormProblem[] = [];
  if (mode === 'create') {
    const id = form.typeId.trim();
    if (!id) problems.push('TYPE_ID_REQUIRED');
    else if (id.length > MAX_TYPE_ID_LENGTH || !TYPE_ID_PATTERN.test(id)) {
      problems.push('TYPE_ID_INVALID');
    }
  }
  const name = form.name.trim();
  if (!name) problems.push('NAME_REQUIRED');
  else if (name.length > MAX_TYPE_NAME_LENGTH) problems.push('NAME_TOO_LONG');
  if (Boolean(form.blockNamespace) !== Boolean(form.blockMajor)) problems.push('BLOCK_INCOMPLETE');

  const actionProblems: ActionProblem[] = [];
  const seen = new Set<string>();
  for (const slot of ACTION_SLOTS) {
    for (const draft of form.actions[slot]) {
      const add = (field: ActionProblem['field']) =>
        actionProblems.push({ slot, rowId: draft.rowId, field });
      const id = draft.id.trim();
      if (!SLUG_PATTERN.test(id)) add('id');
      else if (seen.has(id)) add('id_duplicate');
      seen.add(id);
      if (!draft.label.trim()) add('label');
      if (draft.icon.trim() && !SLUG_PATTERN.test(draft.icon.trim())) add('icon');
      if (!PERMISSION_PATTERN.test(draft.requires.trim())) add('requires');
      if (draft.targetKind === 'pipeline' && !draft.pipelineId) add('pipeline');
      if (draft.targetKind === 'link') {
        const route = draft.route.trim();
        if (!route.startsWith('/') || route.startsWith('//')) add('route');
      }
    }
  }
  return {
    problems,
    actionProblems,
    isValid: problems.length === 0 && actionProblems.length === 0,
  };
}

/** Slots that already hold the most actions the API accepts. */
export const slotIsFull = (drafts: ActionDraft[]): boolean => drafts.length >= MAX_ACTIONS_PER_SLOT;

/** Move one row up or down; out-of-range moves return the list unchanged. */
export function moveRow<T>(list: T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta;
  if (index < 0 || index >= list.length || target < 0 || target >= list.length) return list;
  const copy = [...list];
  [copy[index], copy[target]] = [copy[target]!, copy[index]!];
  return copy;
}

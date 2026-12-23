import { describe, expect, it } from 'vitest';
import type { CollectionType } from '../../../types';
import {
  emptyForm,
  formFromType,
  moveRow,
  newActionDraft,
  slotIsFull,
  toCreateInput,
  toUpdateInput,
  validateForm,
} from '../model';

const type: CollectionType = {
  typeId: 'voice',
  name: 'Voice',
  description: 'Voice sessions',
  icon: 'mic',
  allowedItemKinds: ['asset'],
  allowedMediaTypes: ['audio', 'video'],
  noDuplicateAssets: true,
  versioned: false,
  block: { namespace: 'voice_ns' },
  actions: {
    toolbar: [
      {
        id: 'export',
        label: 'Export',
        requires: 'collections:read',
        target: { kind: 'pipeline', pipelineId: 'p-1', input: 'items' },
      },
    ],
    itemMenu: [
      {
        id: 'open',
        labelKey: 'A.OPEN',
        requires: 'collections:read',
        target: { kind: 'link', route: '/x' },
      },
    ],
    bulkBar: [],
  },
  isSystem: false,
  version: 4,
  createdAt: '',
  createdBy: '',
  updatedAt: '',
  updatedBy: '',
};

describe('form conversion', () => {
  it('round trips a type through the form', () => {
    const form = formFromType(type);
    expect(form.allowedMediaTypes).toBe('audio, video');
    expect(form.actions.itemMenu[0]).toMatchObject({
      label: 'A.OPEN',
      targetKind: 'link',
      route: '/x',
    });
    const update = toUpdateInput(form, 4);
    expect(update).toMatchObject({
      expectedVersion: 4,
      name: 'Voice',
      allowedMediaTypes: ['audio', 'video'],
      block: { namespace: 'voice_ns' },
    });
    expect(update.actions?.toolbar?.[0]).toEqual({
      id: 'export',
      label: 'Export',
      requires: 'collections:read',
      target: { kind: 'pipeline', pipelineId: 'p-1', input: 'items' },
    });
  });

  it('sends block null on update when the block was removed, and omits it on create', () => {
    const form = { ...formFromType(type), blockNamespace: '' };
    expect(toUpdateInput(form, 4).block).toBeNull();
    expect(toCreateInput({ ...form, typeId: ' voice ' })).toMatchObject({ typeId: 'voice' });
    expect(toCreateInput(form).block).toBeUndefined();
  });
});

describe('validateForm', () => {
  it('needs a valid id on create and a name; a block is a namespace alone', () => {
    expect(validateForm(emptyForm(), 'create').problems).toEqual([
      'TYPE_ID_REQUIRED',
      'NAME_REQUIRED',
    ]);
    expect(
      validateForm({ ...emptyForm(), typeId: 'bad id', name: 'x' }, 'create').problems
    ).toEqual(['TYPE_ID_INVALID']);
    expect(
      validateForm({ ...emptyForm(), name: 'x', blockNamespace: 'ns' }, 'edit').problems
    ).toEqual([]);
    expect(validateForm({ ...emptyForm(), typeId: 'ok', name: 'x' }, 'create').isValid).toBe(true);
  });

  it('checks each action and ids across slots', () => {
    const form = { ...emptyForm(), name: 'x' };
    const a = { ...newActionDraft(), id: 'same', label: 'A', pipelineId: 'p' };
    const b = {
      ...newActionDraft(),
      id: 'same',
      label: '',
      targetKind: 'link' as const,
      route: '//evil',
    };
    form.actions = { toolbar: [a], itemMenu: [b], bulkBar: [] };
    const fields = validateForm(form, 'edit').actionProblems.map((p) => `${p.slot}:${p.field}`);
    expect(fields).toEqual(['itemMenu:id_duplicate', 'itemMenu:label', 'itemMenu:route']);
  });

  it('flags a pipeline action without a pipeline and a bad capability', () => {
    const form = { ...emptyForm(), name: 'x' };
    form.actions.bulkBar = [{ ...newActionDraft(), id: 'go', label: 'Go', requires: 'nope' }];
    expect(validateForm(form, 'edit').actionProblems.map((p) => p.field)).toEqual([
      'requires',
      'pipeline',
    ]);
  });
});

describe('rows', () => {
  it('moves within bounds only and reports a full slot at ten', () => {
    expect(moveRow([1, 2, 3], 0, 1)).toEqual([2, 1, 3]);
    expect(moveRow([1, 2, 3], 0, -1)).toEqual([1, 2, 3]);
    expect(moveRow([1, 2, 3], 2, 1)).toEqual([1, 2, 3]);
    expect(slotIsFull(Array.from({ length: 10 }, newActionDraft))).toBe(true);
    expect(slotIsFull(Array.from({ length: 9 }, newActionDraft))).toBe(false);
  });
});

describe('the block a type binds', () => {
  it('is sent as a namespace with no major', () => {
    const form = { ...emptyForm(), typeId: 'voice', name: 'Voice', blockNamespace: 'voice_ns' };
    expect(toCreateInput(form).block).toEqual({ namespace: 'voice_ns' });
  });
});

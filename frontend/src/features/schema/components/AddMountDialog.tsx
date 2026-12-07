/**
 * Mount a published block major into a profile.
 *
 * Three decisions here belong to the MOUNT rather than to the block, which is why the block
 * cannot supply defaults for them:
 *
 * * **Cardinality** — the wrapper differs per mount, so the same block is `one` at one path
 *   and `many` at another. A mount declaring neither cardinality nor `required` is refused
 *   (`SCHEMA-057`) rather than defaulted, because silence there is a missing decision.
 * * **Purposes** apply to representation blocks only: they pick which renditions (master,
 *   proxy…) the block describes, and none picked means every rendition. The form shows them
 *   only when the selected block is a representation block rather than asking and then
 *   rejecting.
 * * **The major** is pinned explicitly. Only `active` majors are offered — a draft is not
 *   pinnable and an archived one can no longer be resolved.
 */

import { useMemo, useState } from 'react';

import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  ComboBox,
  ComboBoxItem,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  ignoreCleared,
} from '@/shared/components/ui/primitives';

import { useBlockVersions, useSchemaBlocksInfinite } from '../api';
import { MOUNT_PURPOSES } from '../types';
import type { CreateMountInput, MountCardinality, MountPurpose, SchemaBlock } from '../types';

/** Literal keys, so the i18n sync check can see every label this dialog renders. */
const PURPOSE_LABEL_KEYS: Record<MountPurpose, string> = {
  source: 'MOUNTS.PURPOSE_SOURCE',
  master: 'MOUNTS.PURPOSE_MASTER',
  proxy: 'MOUNTS.PURPOSE_PROXY',
  stem: 'MOUNTS.PURPOSE_STEM',
  still: 'MOUNTS.PURPOSE_STILL',
  text: 'MOUNTS.PURPOSE_TEXT',
  analysis: 'MOUNTS.PURPOSE_ANALYSIS',
};

interface AddMountDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateMountInput) => void;
  isPending: boolean;
}

export function AddMountDialog({ isOpen, onClose, onSubmit, isPending }: AddMountDialogProps) {
  const { t } = useI18n(['schema', 'common']);

  const [blockId, setBlockId] = useState<string | null>(null);
  const [major, setMajor] = useState<number | null>(null);
  const [path, setPath] = useState('');
  const [cardinality, setCardinality] = useState<MountCardinality>('one');
  const [purposes, setPurposes] = useState<MountPurpose[]>([]);
  const [required, setRequired] = useState(false);

  const blocksQuery = useSchemaBlocksInfinite({ pageSize: 200 });
  const blocks = useMemo<SchemaBlock[]>(
    () => blocksQuery.data?.pages.flatMap((page) => page.data.items) ?? [],
    [blocksQuery.data]
  );
  const selectedBlock = blocks.find((block) => block.blockId === blockId);

  const versionsQuery = useBlockVersions(blockId ?? undefined);
  // Only an ACTIVE major is pinnable: a draft is not resolvable and an archived one is gone.
  const pinnable = useMemo(
    () => (versionsQuery.data ?? []).filter((version) => version.status === 'active'),
    [versionsQuery.data]
  );

  /**
   * Choosing a block resets the major and seeds the path.
   *
   * Done in the event handler rather than in an effect keyed on `blockId`. Two reasons, and
   * the second is the load-bearing one: an effect that calls `setState` triggers a cascading
   * render (and the lint rule that forbids it), and more importantly a major number is only
   * meaningful WITHIN its block — carrying major 2 across from a previous selection would pin
   * something unrelated. The path is seeded from the namespace because that is the path in
   * the overwhelmingly common case, and stays editable because a block may be mounted
   * elsewhere deliberately.
   */
  const selectBlock = (nextBlockId: string) => {
    setBlockId(nextBlockId);
    setMajor(null);
    const block = blocks.find((candidate) => candidate.blockId === nextBlockId);
    setPath(block?.namespace ?? '');
    setPurposes([]);
  };

  const isRepresentation = selectedBlock?.scope === 'representation';
  const togglePurpose = (purpose: MountPurpose, selected: boolean) =>
    setPurposes((current) =>
      selected ? [...current, purpose] : current.filter((value) => value !== purpose)
    );
  const isValid = Boolean(blockId) && major !== null && path.trim().length > 0;

  const handleClose = () => {
    setBlockId(null);
    setMajor(null);
    setPath('');
    setCardinality('one');
    setPurposes([]);
    setRequired(false);
    onClose();
  };

  const handleSubmit = () => {
    if (!isValid || !blockId || major === null) return;
    const input: CreateMountInput = {
      kind: 'path',
      blockId,
      major,
      path: path.trim(),
      cardinality,
      required,
    };
    // Only a representation block takes purposes; the server refuses them on any other scope.
    if (isRepresentation && purposes.length > 0) input.purposes = purposes;
    onSubmit(input);
  };

  // A block whose majors are all drafts or archived (`resolvableMajor: null`) has nothing a
  // mount could pin, so it is not offered. `latestMajor > 0` still guards a server that
  // predates `resolvableMajor` (the field is then absent, not null).
  //
  // Labelled by DISPLAY NAME, with the namespace as the secondary line: the namespace is the
  // identity, but it is not what a person recognises a block by. `textValue` carries both,
  // so typing either one narrows the list.
  const blockItems = useMemo(
    () =>
      blocks
        .filter(
          (block) =>
            block.status === 'active' && block.latestMajor > 0 && block.resolvableMajor !== null
        )
        .map((block) => {
          const name = block.displayName || block.namespace;
          return {
            id: block.blockId,
            name,
            detail: `${block.namespace} · ${
              block.plane === 'segment' ? t('BLOCKS.PLANE_SEGMENT') : t('BLOCKS.PLANE_ASSET')
            }`,
            textValue: name === block.namespace ? name : `${name} · ${block.namespace}`,
          };
        }),
    [blocks, t]
  );

  const majorItems = useMemo(
    () =>
      pinnable.map((version) => ({
        id: String(version.major),
        label: t('MAJORS.MAJOR_LABEL', { major: version.major }),
      })),
    [pinnable, t]
  );

  const cardinalityItems = [
    { id: 'one', label: t('MOUNTS.CARDINALITY_ONE') },
    { id: 'many', label: t('MOUNTS.CARDINALITY_MANY') },
  ];

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('MOUNTS.ADD_TITLE')}>
      <h2 className="text-lg font-semibold text-text">{t('MOUNTS.ADD_TITLE')}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('MOUNTS.ADD_DESC')}</p>

      <div className="mt-4 space-y-4">
        <ComboBox
          label={t('MOUNTS.FIELD_BLOCK')}
          items={blockItems}
          selectedKey={blockId}
          onSelectionChange={(key) => {
            // Typing over a chosen block reports `null`; the choice stands until another is made.
            if (key !== null) selectBlock(key);
          }}
          placeholder={t('MOUNTS.FIELD_BLOCK_PLACEHOLDER')}
        >
          {(item) => (
            <ComboBoxItem id={item.id} textValue={item.textValue}>
              <span className="flex min-w-0 flex-col">
                <span className="truncate text-sm text-text">{item.name}</span>
                <span className="truncate font-mono text-[11px] text-text-secondary">
                  {item.detail}
                </span>
              </span>
            </ComboBoxItem>
          )}
        </ComboBox>

        {blockId && versionsQuery.isLoading && (
          <p className="flex items-center gap-2 text-xs text-text-secondary">
            <Spinner size="sm" />
            {t('MOUNTS.LOADING_MAJORS')}
          </p>
        )}

        {blockId && !versionsQuery.isLoading && majorItems.length === 0 && (
          <p className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
            {t('MOUNTS.NO_PINNABLE_MAJORS')}
          </p>
        )}

        {majorItems.length > 0 && (
          <Select
            label={t('MOUNTS.FIELD_MAJOR')}
            items={majorItems}
            selectedKey={major === null ? null : String(major)}
            onSelectionChange={ignoreCleared((key) => setMajor(Number(key)))}
            placeholder={t('MOUNTS.FIELD_MAJOR_PLACEHOLDER')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        )}

        <div>
          <Input
            label={t('MOUNTS.FIELD_PATH')}
            placeholder={t('MOUNTS.FIELD_PATH_PLACEHOLDER')}
            value={path}
            onChange={setPath}
          />
          <p className="mt-1 text-xs text-text-secondary">{t('MOUNTS.FIELD_PATH_HINT')}</p>
        </div>

        <div>
          <div>
            <Select
              label={t('MOUNTS.FIELD_CARDINALITY')}
              items={cardinalityItems}
              selectedKey={cardinality}
              onSelectionChange={ignoreCleared((key) =>
                setCardinality(String(key) as MountCardinality)
              )}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            <p className="mt-1 text-xs text-text-secondary">{t('MOUNTS.FIELD_CARDINALITY_HINT')}</p>
          </div>
        </div>

        {isRepresentation && (
          <fieldset>
            <legend className="text-sm font-medium text-text">{t('MOUNTS.FIELD_PURPOSES')}</legend>
            <p className="mt-1 text-xs text-text-secondary">{t('MOUNTS.FIELD_PURPOSES_HINT')}</p>
            <div className="mt-2 flex flex-wrap gap-x-4 gap-y-2">
              {MOUNT_PURPOSES.map((purpose) => (
                <Checkbox
                  key={purpose}
                  isSelected={purposes.includes(purpose)}
                  onChange={(selected) => togglePurpose(purpose, selected)}
                >
                  {t(PURPOSE_LABEL_KEYS[purpose])}
                </Checkbox>
              ))}
            </div>
          </fieldset>
        )}

        <Checkbox isSelected={required} onChange={setRequired}>
          {t('MOUNTS.FIELD_REQUIRED')}
        </Checkbox>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('COMMON.SAVING') : t('MOUNTS.ADD_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}

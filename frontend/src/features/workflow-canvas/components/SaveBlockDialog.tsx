/**
 * SaveBlockDialog — name a selection and keep it.
 *
 * Shows the selection as the block will read in the palette: its member count
 * and the edges that will travel with it. The one thing worth explaining before
 * the user commits is what does NOT come along — edges to nodes outside the
 * selection — because that is the difference between "I saved my transcode" and
 * "I saved my transcode and its trigger".
 */

import { memo, useCallback, useMemo, useState } from 'react';
import { Boxes } from 'lucide-react';
import {
  Dialog,
  Button,
  Input,
  TextArea,
  Select,
  SelectItem,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useApiError } from '@/shared/api';
import { useBlocks, useSaveBlock, useUpdateBlock } from '../api/blockHooks';
import { extractBlock } from '../utils/blocks';
import { useWorkflowStore } from '../store';
import type { WorkflowNode } from '../utils/connectionValidator';

export interface SaveBlockDialogProps {
  isOpen: boolean;
  /** The nodes to save. Fewer than two and the dialog explains why it cannot. */
  selectedIds: readonly string[];
  onClose: () => void;
  onSaved?: (blockId: string, name: string) => void;
}

export const SaveBlockDialog = memo(
  ({ isOpen, selectedIds, onClose, onSaved }: SaveBlockDialogProps) => {
    const { t } = useI18n('workflows');
    const { handleError } = useApiError();
    const save = useSaveBlock();
    const update = useUpdateBlock();
    const { data: blocks } = useBlocks();
    const tenantBlocks = (blocks ?? []).filter((b) => b.origin === 'tenant');
    // Empty = save as a new block; a block id = save this selection over it.
    const [replaceId, setReplaceId] = useState('');
    const replacing = tenantBlocks.find((b) => b.blockId === replaceId);
    const [name, setName] = useState('');
    const [description, setDescription] = useState('');

    const { memberCount, edgeCount, externalEdgeCount } = useMemo(() => {
      const { nodes, edges } = useWorkflowStore.getState();
      const ids = new Set(selectedIds);
      const inner = edges.filter((e) => ids.has(e.source) && ids.has(e.target)).length;
      const touching = edges.filter((e) => ids.has(e.source) !== ids.has(e.target)).length;
      return {
        memberCount: nodes.filter((n) => ids.has(n.id)).length,
        edgeCount: inner,
        externalEdgeCount: touching,
      };
    }, [selectedIds]);

    const tooFew = memberCount < 2;
    const pending = save.isPending || update.isPending;
    const canSave = !tooFew && (!!replacing || name.trim().length > 0) && !pending;

    const handleClose = useCallback(() => {
      setName('');
      setDescription('');
      onClose();
    }, [onClose]);

    const handleSave = useCallback(async () => {
      if (!canSave) return;
      const { nodes, edges } = useWorkflowStore.getState();
      const body = extractBlock(nodes as unknown as WorkflowNode[], edges, selectedIds, {
        name: name.trim(),
        description: description.trim(),
      });
      try {
        const saved = replacing
          ? await update.mutateAsync({
              blockId: replacing.blockId,
              body: {
                members: body.members,
                edges: body.edges,
                ...(name.trim() ? { name: name.trim() } : {}),
                ...(description.trim() ? { description: description.trim() } : {}),
                expectedRevision: replacing.revision,
              },
            })
          : await save.mutateAsync(body);
        onSaved?.(saved.blockId, saved.name);
        handleClose();
      } catch (error) {
        handleError(error);
      }
    }, [
      canSave,
      selectedIds,
      name,
      description,
      save,
      update,
      replacing,
      onSaved,
      handleClose,
      handleError,
    ]);

    return (
      <Dialog isOpen={isOpen} onClose={handleClose} size="md" aria-label={t('BLOCKS.SAVE_TITLE')}>
        <div className="flex flex-col gap-4">
          <div className="flex items-start gap-3">
            <span className="mt-0.5 flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary">
              <Boxes className="h-4 w-4" />
            </span>
            <div>
              <h2 className="text-lg font-semibold text-text">{t('BLOCKS.SAVE_TITLE')}</h2>
              <p className="mt-1 text-sm text-text-secondary">{t('BLOCKS.SAVE_DESCRIPTION')}</p>
            </div>
          </div>

          {tooFew ? (
            <p className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm text-text">
              {t('BLOCKS.TOO_FEW')}
            </p>
          ) : (
            <>
              {tenantBlocks.length > 0 && (
                <Select
                  label={t('BLOCKS.SAVE_TARGET')}
                  items={[
                    { id: '__new', label: t('BLOCKS.SAVE_TARGET_NEW') },
                    ...tenantBlocks.map((b) => ({
                      id: b.blockId,
                      label: t('BLOCKS.SAVE_TARGET_REPLACE', { name: b.name }),
                    })),
                  ]}
                  selectedKey={replaceId || '__new'}
                  onSelectionChange={(key) => setReplaceId(key === '__new' ? '' : String(key))}
                >
                  {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                </Select>
              )}
              {replacing && (
                <p className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-text">
                  {t('BLOCKS.SAVE_REPLACE_NOTE', { name: replacing.name })}
                </p>
              )}
              <Input
                label={t('BLOCKS.NAME')}
                value={name}
                onChange={setName}
                placeholder={replacing ? replacing.name : t('BLOCKS.NAME_PLACEHOLDER')}
                autoFocus
                isRequired={!replacing}
              />
              <TextArea
                label={t('BLOCKS.DESCRIPTION')}
                value={description}
                onChange={setDescription}
                rows={3}
                placeholder={t('BLOCKS.DESCRIPTION_PLACEHOLDER')}
              />
              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                <dt className="text-text-secondary">{t('BLOCKS.SUMMARY_MEMBERS')}</dt>
                <dd className="text-text">{memberCount}</dd>
                <dt className="text-text-secondary">{t('BLOCKS.SUMMARY_EDGES')}</dt>
                <dd className="text-text">{edgeCount}</dd>
                {externalEdgeCount > 0 && (
                  <>
                    <dt className="text-text-secondary">{t('BLOCKS.SUMMARY_EXTERNAL')}</dt>
                    <dd className="text-text-secondary">
                      {t('BLOCKS.SUMMARY_EXTERNAL_NOTE', { count: externalEdgeCount })}
                    </dd>
                  </>
                )}
              </dl>
            </>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="ghost" onPress={handleClose} isDisabled={pending}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button variant="primary" onPress={handleSave} isDisabled={!canSave}>
              {replacing ? t('BLOCKS.SAVE_REPLACE') : t('BLOCKS.SAVE')}
            </Button>
          </div>
        </div>
      </Dialog>
    );
  }
);
SaveBlockDialog.displayName = 'SaveBlockDialog';

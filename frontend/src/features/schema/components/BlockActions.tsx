/**
 * Copy and Delete for one block.
 *
 * **Copy** is how a namespace is "renamed": a new block at a new namespace carrying the
 * source's latest version as its draft. A tenant block is then marked superseded by the copy
 * and deprecated, so its data keeps resolving while new versions go to the copy. A system
 * block is forked instead: the copy is this tenant's own block and the platform block is left
 * as it is. Pipelines and grants that name the old namespace are not changed by either.
 *
 * **Delete** exists only for a block that was never published (`SCHEMA-075` otherwise):
 * stored values name a published block, so it is retired by deprecate and archive instead.
 */

import { useState } from 'react';
import { Copy, Trash2 } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';

import { useI18n } from '@/i18n';
import { Button, Dialog, Input, toast } from '@/shared/components/ui/primitives';

import {
  schemaErrorMessage,
  useBlockConfig,
  useCopySchemaBlock,
  useDeleteSchemaBlock,
} from '../api';
import { isNamespaceValid, namespaceRule } from '../domain';
import type { CopyBlockResult, SchemaBlock } from '../types';

interface BlockActionsProps {
  block: SchemaBlock;
  /** Holds `schemas:create`. */
  canCopy: boolean;
  /** Holds `schemas:delete` and may change a record of this origin. */
  canDelete: boolean;
  /** Whether any version of the block was ever published. */
  published: boolean;
}

export function BlockActions({ block, canCopy, canDelete, published }: BlockActionsProps) {
  const { t } = useI18n(['schema', 'common']);
  const [copying, setCopying] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const copyBlocked = block.supersededBy ? t('BLOCKS.COPY_ALREADY_COPIED') : null;
  const deleteBlocked = published ? t('BLOCKS.DELETE_PUBLISHED') : null;

  return (
    <div className="flex items-center gap-2">
      {canCopy && (
        <Button
          variant="secondary"
          size="sm"
          onPress={() => setCopying(true)}
          isDisabled={Boolean(copyBlocked)}
          aria-describedby={copyBlocked ? 'block-copy-reason' : undefined}
        >
          <Copy className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('BLOCKS.COPY')}
        </Button>
      )}
      {canCopy && copyBlocked && (
        <span id="block-copy-reason" className="text-xs text-text-secondary">
          {copyBlocked}
        </span>
      )}
      {canDelete && (
        <Button
          variant="danger"
          size="sm"
          onPress={() => setDeleting(true)}
          isDisabled={Boolean(deleteBlocked)}
          aria-describedby={deleteBlocked ? 'block-delete-reason' : undefined}
        >
          <Trash2 className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('common:ACTIONS.DELETE')}
        </Button>
      )}
      {canDelete && deleteBlocked && (
        <span id="block-delete-reason" className="text-xs text-text-secondary">
          {deleteBlocked}
        </span>
      )}
      {copying && <CopyBlockDialog block={block} onClose={() => setCopying(false)} />}
      {deleting && <DeleteBlockDialog block={block} onClose={() => setDeleting(false)} />}
    </div>
  );
}

function CopyBlockDialog({ block, onClose }: { block: SchemaBlock; onClose: () => void }) {
  const { t } = useI18n(['schema', 'common']);
  const navigate = useNavigate();
  const copy = useCopySchemaBlock(block.blockId);
  const config = useBlockConfig(block.blockId);
  const [namespace, setNamespace] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CopyBlockResult | null>(null);

  const rule = namespaceRule(block.scope, config.data?.appliesTo ?? []);
  const fork = block.origin === 'system';
  const valid =
    isNamespaceValid(namespace, block.scope, rule) && namespace.trim() !== block.namespace;
  const title = t('BLOCKS.COPY_TITLE', { namespace: block.namespace });

  const submit = () => {
    setError(null);
    copy.mutate(
      {
        namespace: namespace.trim(),
        ...(displayName.trim() ? { displayName: displayName.trim() } : {}),
      },
      {
        onSuccess: (copied) => {
          toast.success(t('BLOCKS.COPIED', { namespace: copied.block.namespace }));
          setResult(copied);
        },
        onError: (failure) => setError(schemaErrorMessage(failure, t('BLOCKS.COPY_FAILED'))),
      }
    );
  };

  const openCopy = () => {
    if (!result) return;
    onClose();
    navigate({
      to: '/metadata/schema/blocks/$blockId' as string,
      params: { blockId: result.block.blockId } as Record<string, string>,
    });
  };

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={title}>
      <h2 className="text-lg font-semibold text-text">{title}</h2>
      {result ? (
        <div className="mt-3 space-y-2 text-sm">
          <p className="text-text">{t('BLOCKS.COPIED', { namespace: result.block.namespace })}</p>
          {result.hasDraft && <p className="text-text-secondary">{t('BLOCKS.COPY_HAS_DRAFT')}</p>}
          <p className="text-text-secondary">{result.review.note}</p>
          <div className="flex justify-end gap-2 pt-4">
            <Button variant="ghost" onPress={onClose}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
            <Button variant="primary" onPress={openCopy}>
              {t('BLOCKS.OPEN_COPY')}
            </Button>
          </div>
        </div>
      ) : (
        <>
          <p className="mt-1 text-sm text-text-secondary">
            {fork ? t('BLOCKS.COPY_FORK_DESC') : t('BLOCKS.COPY_SUPERSEDE_DESC')}
          </p>
          <div className="mt-4 space-y-3">
            <Input
              label={t('BLOCKS.COPY_NAMESPACE')}
              value={namespace}
              onChange={setNamespace}
              autoFocus
            />
            {namespace.trim() && !valid && (
              <p className="text-xs text-danger" role="alert">
                {rule === 'ontology'
                  ? t('BLOCKS.NAMESPACE_INVALID_ONTOLOGY', { scope: block.scope })
                  : rule === 'extension'
                    ? t('BLOCKS.NAMESPACE_INVALID_EXTENSION')
                    : t('BLOCKS.FIELD_NAMESPACE_INVALID')}
              </p>
            )}
            <Input
              label={t('BLOCKS.COPY_DISPLAY_NAME')}
              placeholder={block.displayName}
              value={displayName}
              onChange={setDisplayName}
            />
            <p className="text-xs text-text-secondary">{t('BLOCKS.COPY_REVIEW_HINT')}</p>
            {error && (
              <p className="rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
                {error}
              </p>
            )}
          </div>
          <div className="flex justify-end gap-2 pt-6">
            <Button variant="ghost" onPress={onClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={submit}
              isDisabled={!valid || copy.isPending || config.isLoading}
            >
              {copy.isPending ? t('COMMON.SAVING') : t('BLOCKS.COPY')}
            </Button>
          </div>
        </>
      )}
    </Dialog>
  );
}

function DeleteBlockDialog({ block, onClose }: { block: SchemaBlock; onClose: () => void }) {
  const { t } = useI18n(['schema', 'common']);
  const navigate = useNavigate();
  const remove = useDeleteSchemaBlock();
  const [error, setError] = useState<string | null>(null);
  const title = t('BLOCKS.DELETE_TITLE', { namespace: block.namespace });

  const confirm = () => {
    setError(null);
    remove.mutate(block.blockId, {
      onSuccess: () => {
        toast.success(t('BLOCKS.DELETED', { namespace: block.namespace }));
        onClose();
        navigate({ to: '/metadata/schema/blocks' as string });
      },
      onError: (failure) => setError(schemaErrorMessage(failure, t('BLOCKS.DELETE_FAILED'))),
    });
  };

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={title}>
      <h2 className="text-lg font-semibold text-text">{title}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('BLOCKS.DELETE_DESC')}</p>
      {error && (
        <p className="mt-3 rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={confirm} isDisabled={remove.isPending}>
          {t('common:ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}

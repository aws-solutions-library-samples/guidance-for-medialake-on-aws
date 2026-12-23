/**
 * A collection type's bound block, linked to its page in the Schema area.
 *
 * A collection type binds a block by namespace (`type.block.namespace`); the block page is
 * addressed by id, so the namespace is resolved first. A namespace with no block (deleted, or
 * not yet created) shows as plain text with a note rather than a dead link.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';

import { useI18n } from '@/i18n';
import { useSchemaBlockByNamespace } from '@/features/schema/api';

export function TypeBlockLink({ namespace }: { namespace: string }) {
  const { t } = useI18n(['collections', 'common']);
  const block = useSchemaBlockByNamespace(namespace);

  if (!block.data) {
    return (
      <span className="font-mono text-xs text-text-secondary" data-testid="type-block-link">
        {namespace}
        {block.isSuccess && ` · ${t('collections:TYPES_ADMIN.BLOCK_NOT_FOUND')}`}
      </span>
    );
  }
  return (
    <Link
      to={'/metadata/schema/blocks/$blockId' as string}
      params={{ blockId: block.data.blockId } as Record<string, string>}
      className="font-mono text-xs text-primary underline-offset-2 hover:underline"
      aria-label={t('collections:TYPES_ADMIN.OPEN_BLOCK', { namespace })}
      data-testid="type-block-link"
    >
      {namespace}
    </Link>
  );
}

/**
 * Unlink — remove one relationship from a row of a relationship section.
 *
 * The page renderer could add a link (an empty section's "Link something", the header's
 * `⋯` menu) but not remove one: unlinking existed only on the generic screen that types
 * with no designed page used to open on. A mistaken link on a designed page had to be
 * removed somewhere else.
 *
 * ## When a row offers it
 *
 * `canUnlinkRows` (in `relationshipSectionModel.ts`) is the one rule, shared by every
 * renderer:
 *
 * - the server's `link` capability from the context summary, fail-closed, the same gate
 *   an empty section's link button uses;
 * - an OUTGOING section only. The delete route is addressed through the SOURCE entity,
 *   and on an incoming row that is the counterpart, not this page;
 * - not a two-hop (`via`) section, whose rows are another entity's links.
 *
 * Removing asks first, because it cannot be undone from here.
 */

import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Unlink } from 'lucide-react';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';
import { Button, toast } from '@/shared/components/ui/primitives';
import { entityKeys, useDeleteRelationship } from '../../api';

export function UnlinkButton({
  entityId,
  relationshipId,
  name,
}: {
  entityId: string;
  relationshipId: string;
  /** The counterpart's title, for the control's accessible name. */
  name: string;
}) {
  const { t } = useI18n('entities');
  const queryClient = useQueryClient();
  const remove = useDeleteRelationship(entityId);

  const unlink = useCallback(async () => {
    const confirmed = await confirm({
      title: t('RELATIONSHIPS.UNLINK_TITLE'),
      message: t('RELATIONSHIPS.UNLINK_CONFIRM'),
      tone: 'danger',
      confirmLabel: t('RELATIONSHIPS.REMOVE'),
    });
    if (!confirmed) return;
    remove.mutate(relationshipId, {
      onSuccess: () => {
        toast.success(t('RELATIONSHIPS.UNLINK_SUCCESS'));
        // The mutation refreshes the entity and the flat relationship list. The page
        // also holds this section's rows and the summary's counts, keyed under the
        // entity's id, so everything the page reads about it is refreshed.
        void queryClient.invalidateQueries({
          predicate: (query) =>
            query.queryKey[0] === entityKeys.all[0] && query.queryKey.includes(entityId),
        });
      },
      onError: () => toast.error(t('RELATIONSHIPS.UNLINK_ERROR')),
    });
  }, [entityId, queryClient, relationshipId, remove, t]);

  return (
    <Button
      variant="ghost"
      size="sm"
      isIconOnly
      isDisabled={remove.isPending}
      onPress={() => void unlink()}
      aria-label={t('VIEW_RENDERER.RELATIONSHIP_UNLINK', { name })}
      data-testid={`relationship-unlink-${relationshipId}`}
      // Quiet until the row is hovered or the control is focused: a remove icon on
      // every row of every list would outweigh the rows themselves.
      className="shrink-0 text-text-secondary opacity-0 hover:text-danger focus-visible:opacity-100 group-hover/row:opacity-100"
    >
      <Unlink aria-hidden="true" className="size-3.5" />
    </Button>
  );
}

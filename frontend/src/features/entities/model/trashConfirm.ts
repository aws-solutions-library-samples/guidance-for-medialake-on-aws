/**
 * The Move to Trash confirmation, shared by browse cards, the entity page and the
 * legacy detail. It names the entity, says it can be restored, and its button says
 * what happens ("Move to Trash"), so no surface shows a bare "Delete Entity".
 */

type Translate = (key: string, values?: Record<string, unknown>) => string;

export interface TrashConfirmOptions {
  title: string;
  message: string;
  tone: 'danger';
  confirmLabel: string;
}

export function trashConfirmOptions(
  t: Translate,
  name: string | undefined,
  retentionDays: number
): TrashConfirmOptions {
  const trimmed = name?.trim();
  return {
    title: trimmed ? t('DELETE.TITLE', { name: trimmed }) : t('DELETE.TITLE_UNNAMED'),
    message: t('DELETE.CONFIRM', { days: retentionDays }),
    tone: 'danger',
    confirmLabel: t('DELETE.ACTION'),
  };
}

/** The toast after a successful move, naming the entity when the caller knows it. */
export function trashedMessage(t: Translate, name: string | undefined): string {
  const trimmed = name?.trim();
  return trimmed ? t('DELETE.SUCCESS_NAMED', { name: trimmed }) : t('DELETE.SUCCESS');
}

/**
 * EntityAliases — the entity's other names, under its title.
 *
 * An entity's aliases were shown only on the generic screen that types with no designed
 * page used to open on. A designed page never showed them, so a person recorded under two
 * spellings showed one. Both header arrangements mount this, so every entity page does.
 *
 * Renders nothing for an entity with no aliases.
 */

import { useI18n } from '@/i18n';

export interface EntityAliasesProps {
  aliases?: readonly string[] | null;
  className?: string;
  'data-testid'?: string;
}

export function EntityAliases({
  aliases,
  className,
  'data-testid': testId = 'entity-aliases',
}: EntityAliasesProps) {
  const { t } = useI18n('entities');
  const names = (aliases ?? []).map((alias) => alias.trim()).filter(Boolean);
  if (names.length === 0) return null;
  return (
    <p className={className} data-testid={testId}>
      <span className="text-xs text-text-secondary">{t('DETAIL.ALSO_KNOWN_AS')}</span>{' '}
      <span className="break-words text-xs text-text">{names.join(', ')}</span>
    </p>
  );
}

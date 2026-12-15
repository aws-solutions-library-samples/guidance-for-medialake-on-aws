/**
 * PrincipalPicker — pick a person or team to share a collection with.
 *
 * Replaces typing a raw user id, which is unusable: ids are opaque, and a typo
 * silently grants access to nothing while looking like it worked.
 *
 * ## Why this reads from the Collections API
 *
 * The obvious source is `GET /users` + `GET /teams`. Those routes are gated on the
 * tenant-wide `users:list` / `teams:list` **administrative** capabilities, while
 * sharing a collection is gated on `collections.grants:add`. The two are
 * unrelated, so calling them from the browser leaves a legitimate collection owner
 * who is not a user administrator with a 403 and an empty picker — able to share,
 * with nobody to share with.
 *
 * So the directory comes from `GET /collections/shareable-principals`, which is
 * gated on the sharing capability and performs the privileged read inside the
 * service on its own identity, returning only id, display name and email. The
 * caller needs no directory authority at all.
 *
 * ## Interaction
 *
 * A combobox rather than a search box over a list: it collapses to one line, opens
 * on focus, filters as you type, and is a single tab stop with the listbox
 * semantics screen readers expect from React Aria. Filtering matches name, email
 * and id, since people search by any of the three.
 */

import { useMemo, useState } from 'react';
import { Users2, User as UserIcon } from 'lucide-react';
import { ComboBox, ComboBoxItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useShareablePrincipals } from '../api';

export type PrincipalType = 'user' | 'team';

export interface PrincipalSelection {
  id: string;
  type: PrincipalType;
  label: string;
}

/** A row in the picker. `secondary` disambiguates two people with one name. */
interface PrincipalOption {
  id: string;
  label: string;
  secondary?: string;
}

export interface PrincipalPickerProps {
  principalType: PrincipalType;
  value: string;
  onChange: (selection: PrincipalSelection) => void;
  /** Principals already granted access — excluded rather than offered twice. */
  excludeIds?: string[];
  isDisabled?: boolean;
}

export function PrincipalPicker({
  principalType,
  value,
  onChange,
  excludeIds = [],
  isDisabled,
}: PrincipalPickerProps) {
  const { t } = useI18n(['collections', 'common']);
  const [query, setQuery] = useState('');

  // Already warm: the collection screen prefetches this on open.
  const { data, isLoading, isError } = useShareablePrincipals();

  const excluded = useMemo(() => new Set(excludeIds), [excludeIds]);

  const options = useMemo<PrincipalOption[]>(() => {
    const source =
      principalType === 'user'
        ? (data?.users ?? []).map((u) => ({ id: u.id, label: u.name, secondary: u.email }))
        : (data?.teams ?? []).map((tm) => ({ id: tm.id, label: tm.name }));
    // Someone who already has access is removed, not shown disabled: a combobox
    // offering unselectable rows is just a dead end you have to read past.
    return source.filter((o) => !excluded.has(o.id));
  }, [principalType, data, excluded]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter(
      (o) =>
        o.label.toLowerCase().includes(q) ||
        (o.secondary?.toLowerCase().includes(q) ?? false) ||
        o.id.toLowerCase().includes(q)
    );
  }, [options, query]);

  const Icon = principalType === 'user' ? UserIcon : Users2;
  const label = principalType === 'user' ? t('SHARE.FIND_USER') : t('SHARE.FIND_TEAM');

  // Keep the chosen principal's name in the field after selection, so the field
  // shows who was picked rather than reverting to whatever was typed.
  const selected = options.find((o) => o.id === value);
  const inputValue = selected && !query ? selected.label : query;

  return (
    <div className="space-y-1" data-testid="principal-picker">
      <ComboBox<PrincipalOption>
        label={label}
        items={filtered}
        inputValue={inputValue}
        onInputChange={setQuery}
        selectedKey={value || null}
        onSelectionChange={(key) => {
          if (!key) return;
          const option = options.find((o) => o.id === key);
          if (!option) return;
          setQuery('');
          onChange({ id: option.id, type: principalType, label: option.label });
        }}
        placeholder={label}
        menuTrigger="focus"
        isDisabled={isDisabled || isLoading}
      >
        {(option) => (
          <ComboBoxItem key={option.id} id={option.id} textValue={option.label}>
            <span className="flex min-w-0 items-center gap-2">
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="truncate">{option.label}</span>
              {option.secondary && (
                <span className="truncate text-xs text-text-secondary">{option.secondary}</span>
              )}
            </span>
          </ComboBoxItem>
        )}
      </ComboBox>

      {/* The directory is capped, so a search can legitimately miss somebody. Saying
          so is the difference between "not found" and "not looked at". */}
      {!isError &&
        !isLoading &&
        (principalType === 'user' ? data?.truncated.users : data?.truncated.teams) && (
          <p className="text-xs text-text-secondary" data-testid="principal-truncated">
            {t('SHARE.DIRECTORY_TRUNCATED')}
          </p>
        )}

      {/* A caller without the sharing capability gets a 403 here. Say so, rather
          than presenting an empty list that looks like an empty tenant. */}
      {isError ? (
        <p className="text-xs text-[var(--color-danger)]" data-testid="principal-error">
          {t('SHARE.DIRECTORY_UNAVAILABLE')}
        </p>
      ) : !isLoading && options.length === 0 ? (
        <p className="text-xs text-text-secondary" data-testid="principal-empty">
          {t('SHARE.NO_PRINCIPALS')}
        </p>
      ) : null}
    </div>
  );
}

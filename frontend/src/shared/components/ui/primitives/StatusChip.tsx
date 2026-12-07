/**
 * StatusChip — the node settings panel's status words.
 *
 * A 20 px pill, 12 px text at weight 500 with a 12 px icon, that never wraps. The
 * kinds are fixed here so every box says a status the same way:
 *
 * - `must-set`: a required value with no default. Warning tone while empty, then
 *   neutral with a check once set. Weight 600 in BOTH states: the weight is what tells
 *   it from Pre-filled at a glance, and it must not change as the user types.
 * - `pre-filled`: a required value that has a default.
 * - `changed`: differs from its default; the fixed Changed teal and a dot.
 * - `fixed-lock`: a value the configuration fixes. `fixed-link`: one decided by
 *   another field (Set in Parameters).
 * - `error`: the value is invalid.
 *
 * The words are the caller's (translated); the chip never relies on colour alone,
 * because every kind carries an icon and its label.
 */

import { clsx } from 'clsx';
import { AlertCircle, Check, CircleDashed, Link2, Lock, XCircle } from 'lucide-react';
import type { HTMLAttributes, ReactNode } from 'react';

export type StatusChipKind =
  | 'must-set'
  | 'pre-filled'
  | 'changed'
  | 'fixed-lock'
  | 'fixed-link'
  | 'error';

export interface StatusChipProps extends Omit<HTMLAttributes<HTMLSpanElement>, 'children'> {
  kind: StatusChipKind;
  /** The chip's words, already translated. */
  children: ReactNode;
  /** `must-set` only: the value is now set, so the chip turns neutral with a check. */
  satisfied?: boolean;
}

// Literal class strings: Tailwind only generates classes it can read in the source.
const warningTint =
  'bg-[color-mix(in_srgb,var(--tier-warning-raw)_calc(var(--tier-fill-alpha)*100%),transparent)]';
const dangerTint =
  'bg-[color-mix(in_srgb,var(--tier-danger-raw)_calc(var(--tier-fill-alpha)*100%),transparent)]';

const neutral = 'bg-[var(--field-group-card)] text-[var(--color-text-secondary)]';

function kindClasses(kind: StatusChipKind, satisfied: boolean): string {
  switch (kind) {
    case 'must-set':
      return clsx(
        'font-semibold',
        satisfied ? neutral : clsx(warningTint, 'text-[var(--tier-warning-ink)]')
      );
    case 'pre-filled':
      return neutral;
    case 'changed':
      return 'bg-[var(--changed-fill)] text-[var(--changed-ink)]';
    case 'fixed-lock':
    case 'fixed-link':
      return neutral;
    case 'error':
      return clsx(dangerTint, 'text-[var(--tier-danger-ink)]');
  }
}

function KindIcon({ kind, satisfied }: { kind: StatusChipKind; satisfied: boolean }) {
  const cls = 'h-3 w-3 shrink-0';
  switch (kind) {
    case 'must-set':
      return satisfied ? (
        <Check aria-hidden="true" className={cls} />
      ) : (
        <AlertCircle aria-hidden="true" className={cls} />
      );
    case 'pre-filled':
      return <CircleDashed aria-hidden="true" className={cls} />;
    case 'changed':
      return <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full bg-current" />;
    case 'fixed-lock':
      return <Lock aria-hidden="true" className={cls} />;
    case 'fixed-link':
      return <Link2 aria-hidden="true" className={cls} />;
    case 'error':
      return <XCircle aria-hidden="true" className={cls} />;
  }
}

export function StatusChip({
  kind,
  satisfied = false,
  children,
  className,
  ...props
}: StatusChipProps) {
  return (
    <span
      {...props}
      data-kind={kind}
      data-satisfied={kind === 'must-set' ? String(satisfied) : undefined}
      className={clsx(
        'inline-flex h-5 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2',
        'text-xs font-medium leading-none',
        kindClasses(kind, satisfied),
        className
      )}
    >
      <KindIcon kind={kind} satisfied={satisfied} />
      {children}
    </span>
  );
}

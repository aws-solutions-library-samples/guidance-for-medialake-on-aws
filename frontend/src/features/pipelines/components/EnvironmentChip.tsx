/**
 * EnvironmentChip — environment truth on every surface.
 *
 * Renders one env→version chip per approved mockup: environment
 * swatch, alias name, served version — plus the "N behind" nudge when the
 * alias trails the newest version. Rendered on the canvas header AND on
 * pipeline list rows from the SAME server-computed truth (the chip never
 * derives the gap itself).
 */

import { useI18n } from '@/i18n';
import type { EnvironmentAlias } from '../types';

// Environment swatch colors (semantic tokens / theme CSS variables)

const ENV_SWATCH_CLASS: Record<string, string> = {
  development: 'bg-[var(--color-secondary)]',
  staging: 'bg-[var(--color-accent)]',
  production: 'bg-[var(--color-primary)]',
};

const DEFAULT_SWATCH_CLASS = 'bg-[var(--color-text-secondary)]';

function swatchClass(environment: string | null): string {
  if (!environment) return DEFAULT_SWATCH_CLASS;
  return ENV_SWATCH_CLASS[environment] ?? DEFAULT_SWATCH_CLASS;
}

// Component

export interface EnvironmentChipProps {
  alias: EnvironmentAlias;
  /** Compact mode for dense surfaces (canvas header). */
  compact?: boolean;
  /** Optional press handler (e.g. open the promote flow). */
  onPress?: () => void;
}

export function EnvironmentChip({ alias, compact = false, onPress }: EnvironmentChipProps) {
  const { t } = useI18n('workflows');

  const envLabel = alias.environment ?? alias.alias;
  const behind = alias.versionsBehind > 0;

  const ariaLabel = t('PIPELINES.ENVIRONMENT_CHIP.ARIA_LABEL', {
    environment: envLabel,
    alias: alias.alias,
    version: alias.version,
  });

  const tooltip = behind
    ? t('PIPELINES.ENVIRONMENT_CHIP.BEHIND_TOOLTIP', {
        environment: envLabel,
        count: alias.versionsBehind,
      })
    : t('PIPELINES.ENVIRONMENT_CHIP.UP_TO_DATE_TOOLTIP', { environment: envLabel });

  const chipClasses = [
    'inline-flex items-center gap-1.5 rounded-full border border-[var(--surface-border)]',
    'bg-[var(--surface-bg)] text-text',
    compact ? 'px-2 py-0.5 text-[11px]' : 'px-2.5 py-1 text-xs',
    onPress
      ? 'cursor-pointer transition-colors hover:bg-[var(--surface-bg-hover)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary'
      : '',
  ].join(' ');

  const content = (
    <>
      {/* Env swatch */}
      <span
        className={`h-2 w-2 shrink-0 rounded-full ${swatchClass(alias.environment)}`}
        aria-hidden="true"
      />
      {/* Alias name */}
      <span className="font-medium">{alias.alias}</span>
      {/* Served version */}
      <span className="text-text-secondary">
        {t('PIPELINES.ENVIRONMENT_CHIP.VERSION', { version: alias.version })}
      </span>
      {/* "N behind" nudge */}
      {behind && (
        <span className="rounded-full bg-[var(--color-accent)]/15 px-1.5 py-px font-medium text-[var(--color-accent)]">
          {t('PIPELINES.ENVIRONMENT_CHIP.BEHIND', { count: alias.versionsBehind })}
        </span>
      )}
    </>
  );

  if (onPress) {
    return (
      <button
        type="button"
        onClick={onPress}
        aria-label={ariaLabel}
        title={tooltip}
        className={chipClasses}
      >
        {content}
      </button>
    );
  }

  return (
    <span role="status" aria-label={ariaLabel} title={tooltip} className={chipClasses}>
      {content}
    </span>
  );
}

/** Row of environment chips for a pipeline (list rows / canvas header). */
export interface EnvironmentChipRowProps {
  aliases: EnvironmentAlias[] | undefined;
  compact?: boolean;
  onChipPress?: (alias: EnvironmentAlias) => void;
}

export function EnvironmentChipRow({ aliases, compact, onChipPress }: EnvironmentChipRowProps) {
  if (!aliases || aliases.length === 0) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {aliases.map((alias) => (
        <EnvironmentChip
          key={alias.alias}
          alias={alias}
          compact={compact}
          onPress={onChipPress ? () => onChipPress(alias) : undefined}
        />
      ))}
    </span>
  );
}

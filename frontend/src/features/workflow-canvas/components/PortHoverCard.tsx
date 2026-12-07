/**
 * PortHoverCard — what this port carries, in one card.
 *
 * Hovering a port used to show a native `title` of `"Label (type)"`. That was the
 * only place a type appeared, and with 130 of 163 inputs typed `any` it usually
 * said nothing. This card answers the three questions a user actually has:
 *
 *   - what is this? — the kind, with the same one-line blurb everywhere
 *   - what can I read off it? — the declared output fields, with descriptions
 *   - why won't my connection land? — during a drag, the refusal reason
 *
 * Deliberately plain: no animation, and positioned by the caller — which
 * PORTALS it out of the React Flow viewport, because a node is its own stacking
 * context and a card rendered inside one is painted under the next node however
 * high its z-index. It appears beside a 12px handle, so it must not move the
 * thing you are pointing at.
 */

import { memo } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import {
  KIND_BLURBS,
  KIND_COLORS,
  KIND_ICONS,
  primaryKind,
  type PortDescriptor,
  type PortRejection,
} from '../config/handleKinds';

export interface PortHoverCardProps {
  port: PortDescriptor;
  /** 'input' | 'output' — drives the heading and whether fields are shown. */
  direction: 'input' | 'output';
  /** Set while a connection is being dragged and this port would refuse it. */
  rejection?: PortRejection | null;
  /** Set while a connection is being dragged and this port would accept it. */
  accepting?: boolean;
  className?: string;
  style?: React.CSSProperties;
}

export const PortHoverCard = memo(
  ({ port, direction, rejection, accepting, className, style }: PortHoverCardProps) => {
    const { t } = useI18n('workflows');
    const kind = primaryKind(port);
    const Icon = KIND_ICONS[kind];
    const fields = port.outputSchema ?? [];

    return (
      <div
        role="tooltip"
        className={clsx(
          surfaceClasses('overlay', { rounded: 'lg' }),
          'pointer-events-none w-72 p-2.5 text-left',
          className
        )}
        style={style}
      >
        {/* Identity: glyph, label, and every kind this port carries. */}
        <div className="flex items-start gap-2">
          <span
            aria-hidden
            className="mt-px flex h-5 w-5 flex-shrink-0 items-center justify-center rounded"
            style={{ backgroundColor: KIND_COLORS[kind] }}
          >
            <Icon className="h-3 w-3 text-text-on-primary" />
          </span>
          <div className="min-w-0 flex-1">
            <div className="truncate text-xs font-semibold text-text">{port.label}</div>
            <div className="mt-0.5 flex flex-wrap gap-1">
              {port.kinds.map((k) => (
                <span
                  key={k}
                  className="rounded-full px-1.5 py-px font-mono text-[9px] leading-4"
                  style={{
                    backgroundColor: `color-mix(in srgb, ${KIND_COLORS[k]} 22%, transparent)`,
                    color: KIND_COLORS[k],
                  }}
                >
                  {k}
                </span>
              ))}
              {port.shape && (
                <span className="rounded-full border border-border px-1.5 py-px font-mono text-[9px] leading-4 text-text-secondary">
                  {port.shape}
                </span>
              )}
            </div>
          </div>
        </div>

        {/* What the kind means — one wording, from the contract, never re-phrased. */}
        <p className="mt-1.5 text-[11px] leading-snug text-text-secondary">{KIND_BLURBS[kind]}</p>
        {port.description && (
          <p className="mt-1 text-[11px] leading-snug text-text-secondary">{port.description}</p>
        )}

        {/* Drag feedback: the reason, or the confirmation. */}
        {rejection && (
          <p className="mt-2 rounded-md border border-danger/40 bg-danger/10 px-2 py-1 text-[11px] leading-snug text-danger">
            {rejection.message}
          </p>
        )}
        {accepting && !rejection && (
          <p className="mt-2 rounded-md border border-wf-status-success/40 bg-wf-status-success/10 px-2 py-1 text-[11px] leading-snug text-wf-status-success">
            {t('CANVAS.PORT_ACCEPTS')}
          </p>
        )}

        {/* The fields a consumer may reference — the question the edge cannot answer. */}
        {direction === 'output' && (
          <div className="mt-2 border-t border-surface-overlay pt-1.5">
            <div className="text-[10px] font-medium uppercase tracking-wide text-text-tertiary">
              {t('CANVAS.PORT_FIELDS')}
            </div>
            {fields.length === 0 ? (
              <p className="mt-1 text-[11px] leading-snug text-text-secondary">
                {/* A failure path carries the node's error (error, cause,
                    failed_step) to the steps connected to it, not declared
                    result fields — explain that instead of "not declared yet". */}
                {kind === 'error'
                  ? t('CANVAS.PORT_FIELDS_ERROR')
                  : t('CANVAS.PORT_FIELDS_UNDECLARED')}
              </p>
            ) : (
              <ul className="mt-1 space-y-1">
                {fields.slice(0, 8).map((f) => (
                  <li key={f.path}>
                    <div className="flex items-baseline gap-1.5">
                      <code className="font-mono text-[10px] text-text">{f.path}</code>
                      <span className="font-mono text-[9px] text-text-tertiary">{f.type}</span>
                    </div>
                    <div className="text-[10px] leading-snug text-text-secondary">
                      {f.description}
                    </div>
                  </li>
                ))}
                {fields.length > 8 && (
                  <li className="text-[10px] text-text-tertiary">
                    {t('CANVAS.PORT_FIELDS_MORE', { count: fields.length - 8 })}
                  </li>
                )}
              </ul>
            )}
          </div>
        )}
      </div>
    );
  }
);
PortHoverCard.displayName = 'PortHoverCard';

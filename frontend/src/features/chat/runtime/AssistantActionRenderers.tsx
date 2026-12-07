/**
 * AssistantActionRenderers — renders AG-UI `ui_action` CUSTOM data parts as
 * themed action cards.
 *
 * Replaces the XML-in-text `<response_action>` hack + per-type ResponseActionCard
 * branches. The backend emits `CUSTOM { name: "ui_action", value: {...} }`; this
 * registers a single data-UI renderer that looks the action up in the resolved
 * Chat Capability Registry and renders a generic, schema-driven card — with an
 * optional custom renderer for the few rich actions (canvas, workflow select).
 *
 * Behavior (gate / autoApply / arrivalPath / supersede) comes from the registry
 * entry, not hard-coded maps.
 */
import { useEffect, useMemo, useRef, useState, type ReactElement } from 'react';
import { makeAssistantDataUI } from '@assistant-ui/react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { ResolvedActionCapability, ResolvedChatCapabilities } from './useChatCapabilities';

/** The shape carried by an AG-UI `ui_action` CUSTOM value (from the backend). */
export interface UiActionData {
  actionId: string;
  actionType: string;
  payload: Record<string, unknown>;
  summary?: string;
}

export type ActionApplyHandler = (action: UiActionData, entry?: ResolvedActionCapability) => void;

/** Registry of rich, per-type custom renderers (canvas, workflow select, …). */
export type CustomActionRenderer = (props: {
  data: UiActionData;
  entry: ResolvedActionCapability;
  onApply: () => void;
}) => ReactElement;

/**
 * Build the `ui_action` data-UI component bound to the resolved registry + an
 * apply handler. Returned as a component to mount once inside the runtime tree.
 */
export function makeUiActionRenderer(
  capabilitiesRef: { readonly current: ResolvedChatCapabilities | undefined },
  onApply: ActionApplyHandler,
  customRenderers: Record<string, CustomActionRenderer> = {}
) {
  return makeAssistantDataUI<UiActionData>({
    name: 'ui_action',
    render: ({ data }) => {
      const caps = capabilitiesRef.current;
      const entry = caps?.actions.find((a) => a.type === data.actionType);

      // Fall back to a synthesized entry when the registry hasn't loaded or
      // doesn't list this type, so a proposed action always renders a card
      // rather than silently disappearing.
      const effectiveEntry: ResolvedActionCapability = entry ?? {
        type: data.actionType,
        label: data.actionType,
        description: '',
        payloadSchema: {},
        plane: 'navigation',
        gate: 'confirm',
        autoApplyMs: null,
        arrivalPath: null,
        surface: 'inline',
        channel: 'data',
        supersedes: [],
        customRenderer: null,
      };

      const apply = () => onApply(data, entry);

      const custom = effectiveEntry.customRenderer
        ? customRenderers[effectiveEntry.customRenderer]
        : undefined;
      if (custom) return custom({ data, entry: effectiveEntry, onApply: apply });

      return <GenericActionCard data={data} entry={effectiveEntry} onApply={apply} />;
    },
  });
}

/** The default, schema-driven action card used for every action without a custom renderer. */
export function GenericActionCard({
  data,
  entry,
  onApply,
  applied: appliedProp,
}: {
  data: UiActionData;
  entry: ResolvedActionCapability;
  onApply: () => void;
  /**
   * Whether this action has already been applied, from durable state.
   *
   * Passed in rather than kept locally because the card outlives the render that
   * clicked it: the transcript is replaced by a messages snapshot on the next run,
   * so local state would be lost and the card would offer to apply a second time.
   */
  applied?: boolean;
}) {
  const { t } = useI18n(['chat']);
  const gated = entry.gate !== 'auto';
  const summary = data.summary || entry.label;

  // Auto-gated actions apply themselves once, after autoApplyMs (default 3s).
  const [autoApplied, setAutoApplied] = useState(false);
  const applied = appliedProp ?? autoApplied;
  const firedRef = useRef(false);
  // The countdown must not depend on `onApply`'s identity. Hosts build it inline
  // per render (AssistantChatView, which the React Compiler skips), so keying the
  // timer on it restarted the countdown on every re-render of the chat view, and
  // a view that kept re-rendering never navigated at all. The ref keeps the timer
  // armed once per pending card while still calling the latest handler.
  const onApplyRef = useRef(onApply);
  useEffect(() => {
    onApplyRef.current = onApply;
  }, [onApply]);
  useEffect(() => {
    if (gated || firedRef.current || appliedProp) return undefined;
    const delay = entry.autoApplyMs ?? 3000;
    const timer = setTimeout(() => {
      if (firedRef.current) return;
      firedRef.current = true;
      onApplyRef.current();
      setAutoApplied(true);
    }, delay);
    return () => clearTimeout(timer);
  }, [gated, entry.autoApplyMs, appliedProp]);

  const payloadPreview = useMemo(() => {
    try {
      return JSON.stringify(data.payload, null, 2);
    } catch {
      return '';
    }
  }, [data.payload]);

  return (
    <div
      className={clsx(
        // `min-w-0` + `max-w-full` because the payload below is arbitrary JSON and
        // this card sits in a fixed-width panel. Without them the card grows to the
        // widest line in the payload and takes the Apply button with it: a pipeline
        // change set pushed Apply ~700px beyond the viewport, where it could not be
        // clicked at all. The action then looked broken rather than unconfirmed —
        // the user was told to "review the card above" and had nothing to press.
        'my-2 min-w-0 max-w-full overflow-hidden rounded-xl border p-3 text-sm',
        'border-[var(--color-border)] bg-[var(--color-surface-variant)]/40'
      )}
      role="group"
      aria-label={summary}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="font-medium break-words text-[var(--color-text)]">{entry.label}</div>
          <div className="text-xs break-words text-[var(--color-text-secondary)]">{summary}</div>
        </div>
        <span className="shrink-0 rounded-full bg-[var(--color-surface)] px-2 py-0.5 text-[10px] uppercase tracking-wide text-[var(--color-text-tertiary)]">
          {entry.plane}
        </span>
      </div>

      {payloadPreview && payloadPreview !== '{}' ? (
        // `whitespace-pre-wrap break-words` is what actually contains this — the
        // same pair ToolFallback uses for its argument/result panels. `overflow-auto`
        // alone does not: a `pre` with unwrapped lines reports its full intrinsic
        // width, which widens every ancestor that has no constraint of its own.
        <pre className="mt-2 max-h-32 overflow-auto rounded bg-[var(--color-surface)] p-2 text-[10px] whitespace-pre-wrap break-words text-[var(--color-text-tertiary)]">
          {payloadPreview}
        </pre>
      ) : null}

      {gated ? (
        <div className="mt-2 flex items-center justify-end gap-2">
          {applied ? (
            <span className="text-[10px] text-[var(--color-text-tertiary)]">
              {t('chat:ACTIONS.APPLIED', { defaultValue: 'Applied' })}
            </span>
          ) : null}
          {/* Stays visible after applying, disabled rather than removed: the card
              is the record of what was proposed, and a button that vanishes on
              success reads as the action having been lost. */}
          <button
            type="button"
            onClick={onApply}
            disabled={applied}
            aria-disabled={applied}
            className={clsx(
              'rounded-lg px-3 py-1.5 text-xs font-medium',
              applied
                ? 'cursor-not-allowed bg-[var(--color-surface-variant)] text-[var(--color-text-tertiary)]'
                : 'bg-[var(--color-primary)] text-[var(--color-text-on-primary,#fff)] hover:opacity-90'
            )}
          >
            {entry.gate === 'interrupt'
              ? t('chat:ACTIONS.APPROVE', { defaultValue: 'Approve' })
              : t('chat:ACTIONS.APPLY', { defaultValue: 'Apply' })}
          </button>
        </div>
      ) : (
        <div className="mt-2 flex items-center justify-between gap-2">
          <span className="text-[10px] text-[var(--color-text-tertiary)]">
            {applied
              ? t('chat:ACTIONS.APPLIED', { defaultValue: 'Applied' })
              : t('chat:ACTIONS.APPLYING', { defaultValue: 'Applying automatically…' })}
          </span>
          {!applied ? (
            <button
              type="button"
              onClick={() => {
                if (firedRef.current) return;
                firedRef.current = true;
                onApply();
                setAutoApplied(true);
              }}
              className="rounded-lg bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-[var(--color-text-on-primary,#fff)] hover:opacity-90"
            >
              {t('chat:ACTIONS.APPLY_NOW', { defaultValue: 'Apply now' })}
            </button>
          ) : null}
        </div>
      )}
    </div>
  );
}

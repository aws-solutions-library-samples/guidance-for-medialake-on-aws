/**
 * ModelReferenceField — picker for a node's `model_reference` field.
 *
 * Lists the capability-filtered union of model aliases + onboarded provider
 * models from the Models Service (`/models/selectable`), shows their friendly
 * display names, and stores the stable tagged reference the Models Service
 * resolves (`{kind:'alias',aliasId}` | `{kind:'providerModel',...}`) — never a
 * raw id in the UI. Mirrors the route-target picker in the AI Models feature.
 */

import { Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { useSelectable } from '@/features/ai/models/api/aliasHooks';
import type { Capability, SelectableItem } from '@/features/ai/models/types';
import { itemKey, selectedKeyFromValue } from './modelReference';

export interface ModelReferenceFieldProps {
  capability?: Capability;
  label: string;
  description?: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  error?: string;
  showError?: boolean;
}

export function ModelReferenceField({
  capability,
  label,
  description,
  required,
  value,
  onChange,
  error,
  showError,
}: ModelReferenceFieldProps) {
  const { t } = useI18n('workflows');
  const { data: items = [], isLoading, isError } = useSelectable(capability);
  const selectedKey = selectedKeyFromValue(value);

  /**
   * Models the tenant policy would refuse. They stay in the list, disabled and
   * labelled, so a builder can tell "policy withholds this" apart from "this was
   * never synced". Aliases are never disabled here: their routes are resolved
   * and policy-checked per invocation, and an alias may route around a refused
   * model.
   */
  const isPolicyRefused = (i: SelectableItem) =>
    i.kind === 'providerModel' && i.allowedByPolicy === false;
  /**
   * Models the catalog lists but this service cannot call (a WebSocket-only or
   * voice-changer model). Disabled like a policy refusal, but labelled
   * differently: "policy withholds this" and "this is not supported yet" send a
   * builder to different people.
   */
  const isNotInvocable = (i: SelectableItem) =>
    i.kind === 'providerModel' && typeof i.unsupportedReason === 'string';
  /**
   * Models the provider account is not entitled to. A third label, because the
   * fix is a third one: request access from the provider and sync it — neither
   * a Media Lake release nor a policy edit makes this model callable.
   */
  const isAccessRequired = (i: SelectableItem) =>
    i.kind === 'providerModel' && i.accessRequired === true;
  /**
   * The suffix a disabled model carries, or null for a selectable one. One label
   * per model, in a fixed precedence: not supported by Media Lake, then provider
   * access, then tenant policy — from the blocker furthest from a tenant admin's
   * reach (a Media Lake release) to the nearest (their own policy).
   */
  const unavailableLabel = (i: SelectableItem): string | null => {
    if (isNotInvocable(i)) return t('FORM.MODEL_NOT_INVOCABLE');
    if (isAccessRequired(i)) return t('FORM.MODEL_ACCESS_REQUIRED');
    if (isPolicyRefused(i)) return t('FORM.MODEL_NOT_ALLOWED_BY_POLICY');
    return null;
  };
  const isDisallowed = (i: SelectableItem) =>
    isPolicyRefused(i) || isNotInvocable(i) || isAccessRequired(i);
  const disabledKeys = items.filter(isDisallowed).map(itemKey);

  // A stored selection that the policy now refuses (policy tightened after the
  // node was saved) is surfaced as a field error so the save is blocked here
  // rather than the first run failing with MODEL_NOT_ALLOWED.
  const selectedDisallowed =
    selectedKey !== null && items.some((i) => itemKey(i) === selectedKey && isPolicyRefused(i));
  const selectedNotInvocable =
    selectedKey !== null && items.some((i) => itemKey(i) === selectedKey && isNotInvocable(i));
  // Likewise for a stored selection whose provider access was withdrawn (or never
  // granted): the first run would fail with MODEL_ACCESS_REQUIRED.
  const selectedAccessRequired =
    selectedKey !== null && items.some((i) => itemKey(i) === selectedKey && isAccessRequired(i));

  return (
    <div className="flex flex-col gap-1">
      <Label className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>

      {isLoading ? (
        <div className="flex items-center gap-2 py-2">
          <Spinner size="sm" />
          <span className="text-sm text-text-secondary">{t('LABELS.LOADING')}</span>
        </div>
      ) : isError ? (
        <p className="text-xs text-danger">{t('FORM.ASYNC_OPTIONS_ERROR')}</p>
      ) : (
        <Select
          items={items.map((i) => {
            const unavailable = unavailableLabel(i);
            return {
              id: itemKey(i),
              name: unavailable ? `${i.displayName} — ${unavailable}` : i.displayName,
            };
          })}
          selectedKey={selectedKey}
          disabledKeys={disabledKeys}
          onSelectionChange={(key) => {
            const found = items.find((i) => itemKey(i) === String(key));
            if (!found || isDisallowed(found)) return;
            if (found.kind === 'alias') {
              onChange({ kind: 'alias', aliasId: found.aliasId });
            } else {
              const region = (found as { region?: string }).region;
              onChange({
                kind: 'providerModel',
                providerId: found.providerId,
                providerModelId: found.providerModelId,
                ...(region ? { region } : {}),
              });
            }
          }}
        >
          {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
        </Select>
      )}

      {description && <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>}
      {selectedDisallowed && (
        <p className="text-xs text-danger" role="alert">
          {t('FORM.SELECTED_MODEL_NOT_ALLOWED_BY_POLICY')}
        </p>
      )}
      {selectedNotInvocable && (
        <p className="text-xs text-danger" role="alert">
          {t('FORM.SELECTED_MODEL_NOT_INVOCABLE')}
        </p>
      )}
      {selectedAccessRequired && (
        <p className="text-xs text-danger" role="alert">
          {t('FORM.SELECTED_MODEL_ACCESS_REQUIRED')}
        </p>
      )}
      {showError && error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

export default ModelReferenceField;

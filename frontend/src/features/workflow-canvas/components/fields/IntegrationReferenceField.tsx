/**
 * IntegrationReferenceField — picker for a node's `integration_reference` field.
 *
 * Wraps the shared IntegrationPickerField (health-badged combobox with a
 * "create new" footer) for the workflow canvas node form. Stores the
 * selected integrationId as the field value; at deploy the Deploy Lambda
 * resolves it to a Secrets Manager ARN through the Integration Service and
 * fails closed on unresolvable/inactive references.
 *
 * The field's `provider` / `authMethods` narrow the picker to integrations the
 * deploy will accept, and prefill "create new" with them; `helpUrl` links to
 * the provider's key page while nothing is bound.
 */

import { useI18n } from '@/i18n';
import {
  IntegrationHelpLink,
  IntegrationPickerField,
  safeHelpUrl,
} from '@/shared/components/integrations';
import type { IntegrationType } from '@/features/integrations/types';
import { integrationIdFromValue } from '../../utils/integrationReference';

export interface IntegrationReferenceFieldProps {
  /** Optional IntegrationType filter for the picker (e.g. "openai"). */
  integrationType?: string | null;
  /** Provider the bound integration must be for (e.g. "europeana"). */
  provider?: string | null;
  /** Auth methods the node accepts; the first prefills "create new". */
  authMethods?: string[] | null;
  /** The node type binding it; integrations that list other node types are hidden. */
  nodeType?: string | null;
  /** Node-type-scoped field (`credentialScope: 'node_type'`): only classified integrations. */
  requireNodeType?: boolean;
  /** Provider page where a key can be obtained. */
  helpUrl?: string | null;
  label: string;
  description?: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  /** Shown but not changeable (a setting fixed once its record exists). */
  disabled?: boolean;
  error?: string;
  showError?: boolean;
}

export function IntegrationReferenceField({
  integrationType,
  provider,
  authMethods,
  nodeType,
  requireNodeType,
  helpUrl,
  label,
  description,
  required,
  value,
  onChange,
  disabled,
  error,
  showError,
}: IntegrationReferenceFieldProps) {
  const { t } = useI18n('workflows');
  const integrationId = integrationIdFromValue(value);

  return (
    <div className="flex flex-col gap-1">
      <IntegrationPickerField
        type={(integrationType as IntegrationType | undefined) || undefined}
        provider={provider}
        authMethods={authMethods}
        nodeType={nodeType}
        requireNodeType={requireNodeType}
        helpUrl={helpUrl}
        value={integrationId}
        onSelect={(selectedId) => onChange(selectedId)}
        label={label || t('FORM.INTEGRATION_REFERENCE.LABEL')}
        isRequired={required}
        isDisabled={disabled}
      />
      {!integrationId && safeHelpUrl(helpUrl) && (
        <p className="flex flex-wrap items-center gap-1 text-xs text-[var(--color-text-secondary)]">
          {t('FORM.INTEGRATION_REFERENCE.HELP_HINT')}
          <IntegrationHelpLink href={helpUrl} />
        </p>
      )}
      {description && <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>}
      {showError && error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

export default IntegrationReferenceField;

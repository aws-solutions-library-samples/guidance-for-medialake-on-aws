/**
 * Auth method options for the integration forms.
 *
 * Kept out of the dialog component so the pairing rule can be imported and tested
 * on its own, and so the component module only exports a component.
 */

import type { AuthMethod, IntegrationType } from '@/features/integrations/types';

export const AUTH_METHODS: { id: AuthMethod; labelKey: string }[] = [
  { id: 'basic_auth', labelKey: 'AUTH_METHODS.BASIC_AUTH' },
  { id: 'api_key', labelKey: 'AUTH_METHODS.API_KEY' },
  { id: 'oauth2_client_credentials', labelKey: 'AUTH_METHODS.OAUTH2_CLIENT_CREDENTIALS' },
  // `oauth2_authorization_code` is deliberately NOT offered: the OAuth authorize and
  // callback routes do not exist (out of scope), so an integration created
  // this way can never obtain its initial grant and sits in `pending` forever. The
  // API still accepts the value — this only stops the UI leading users into it.
  { id: 'aws_iam_role', labelKey: 'AUTH_METHODS.AWS_IAM_ROLE' },
  { id: 'opaque', labelKey: 'AUTH_METHODS.OPAQUE' },
];

/**
 * Auth methods the server will accept for a given type.
 *
 * The API enforces a biconditional in `validate_type_auth_method`: `secure_value`
 * only accepts `opaque`, and `opaque` is only accepted for `secure_value`. Offering
 * the full list regardless of type let the form build a request the server always
 * rejects, and the rejection is a 400 the user had no way to anticipate.
 */
export function authMethodsForType(
  selectedType: IntegrationType | ''
): { id: AuthMethod; labelKey: string }[] {
  if (selectedType === 'secure_value') {
    return AUTH_METHODS.filter((m) => m.id === 'opaque');
  }
  // Before a type is chosen, keep `opaque` out of the list: it is only ever valid
  // with `secure_value`, which selects it automatically.
  return AUTH_METHODS.filter((m) => m.id !== 'opaque');
}

/**
 * The auth method to start from for a type. `secure_value` has exactly one valid
 * method, so leaving it unset would ask the user to "choose" from a single option —
 * including when a caller opens the dialog with `defaultType="secure_value"`.
 *
 * `preferred` is a caller's suggestion (a node field's first accepted auth method).
 * It is used only when the type allows it, so a manifest naming a method the form
 * does not offer falls back to an unset choice instead of an invalid pair.
 */
export function initialAuthMethodFor(
  selectedType: IntegrationType | '',
  preferred?: string | null
): AuthMethod | '' {
  if (selectedType === 'secure_value') return 'opaque';
  const offered = authMethodsForType(selectedType).find((m) => m.id === preferred);
  return offered ? offered.id : '';
}

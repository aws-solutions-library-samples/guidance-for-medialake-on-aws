/**
 * What a settings-form schema problem says to the person filling the form.
 *
 * Zod's own messages are written for developers ("Too small: expected number to be
 * >=600", "Invalid string: must match pattern /^\S+( \S+){5}$/"), they are English
 * only, and the production bundle carries none of them: Zod's English locale is
 * tree-shaken out, so every problem read "Invalid input". The form instead says what
 * to change, from its own i18n catalogue. The field's description, shown beside it,
 * explains a format, so a format problem only says that the format is not met.
 */

/** The parts of a Zod issue the words depend on. */
export interface SchemaIssue {
  code: string;
  origin?: string;
  expected?: string;
  minimum?: number | bigint;
  maximum?: number | bigint;
  inclusive?: boolean;
  divisor?: number | bigint;
}

/** An i18n key of the `workflows` namespace and its interpolation values. */
export interface IssueMessage {
  key: string;
  params?: Record<string, number>;
}

const INVALID: IssueMessage = { key: 'FORM.VALUE_INVALID' };

function bound(
  limit: number | bigint | undefined,
  keys: { number: [string, string]; string: string; list: string },
  origin: string | undefined,
  inclusive: boolean | undefined
): IssueMessage {
  if (limit === undefined) return INVALID;
  const value = Number(limit);
  switch (origin) {
    case 'number':
    case 'int':
    case 'bigint':
      return {
        key: inclusive === false ? keys.number[1] : keys.number[0],
        params: { limit: value },
      };
    case 'string':
      return { key: keys.string, params: { count: value } };
    case 'array':
    case 'set':
      return { key: keys.list, params: { count: value } };
    default:
      return INVALID;
  }
}

/**
 * The message for one schema issue. ``actual`` is the value at the issue's path:
 * an absent value is "required", whatever type the schema expected.
 */
export function schemaIssueMessage(issue: SchemaIssue, actual: unknown): IssueMessage {
  switch (issue.code) {
    case 'invalid_type':
      if (actual === undefined) return { key: 'FORM.VALUE_REQUIRED' };
      if (issue.expected === 'int') return { key: 'FORM.VALUE_WHOLE_NUMBER' };
      if (issue.expected === 'number') return { key: 'FORM.VALUE_NUMBER' };
      return INVALID;
    case 'too_small':
      return bound(
        issue.minimum,
        {
          number: ['FORM.VALUE_MIN', 'FORM.VALUE_MIN_EXCLUSIVE'],
          string: 'FORM.VALUE_TEXT_MIN',
          list: 'FORM.TEXT_LIST_MIN',
        },
        issue.origin,
        issue.inclusive
      );
    case 'too_big':
      return bound(
        issue.maximum,
        {
          number: ['FORM.VALUE_MAX', 'FORM.VALUE_MAX_EXCLUSIVE'],
          string: 'FORM.VALUE_TEXT_MAX',
          list: 'FORM.TEXT_LIST_MAX',
        },
        issue.origin,
        issue.inclusive
      );
    case 'not_multiple_of':
      return issue.divisor === undefined
        ? INVALID
        : { key: 'FORM.VALUE_MULTIPLE_OF', params: { limit: Number(issue.divisor) } };
    case 'invalid_format':
      return { key: 'FORM.VALUE_FORMAT' };
    case 'invalid_value':
      return { key: 'FORM.VALUE_CHOICE' };
    default:
      return INVALID;
  }
}

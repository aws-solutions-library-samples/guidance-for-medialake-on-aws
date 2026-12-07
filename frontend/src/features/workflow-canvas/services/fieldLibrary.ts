/**
 * Field Library - Reusable Field Configurations
 *
 * This module provides pre-defined field configurations for common patterns.
 * Node authors can use these fields directly or override specific properties.
 */

import type {
  StringFieldConfig,
  NumberFieldConfig,
  BooleanFieldConfig,
  SelectFieldConfig,
  ArrayFieldConfig,
  NestedFormFieldConfig,
  RegistryFieldConfig,
} from '../types';

/**
 * Common fields shared across many node types.
 */
const common = {
  name: {
    name: 'name',
    label: 'Name',
    type: 'text',
    required: true,
    placeholder: 'Enter a name...',
    maxLength: 100,
    order: 1,
  } as StringFieldConfig,

  description: {
    name: 'description',
    label: 'Description',
    type: 'textarea',
    placeholder: 'Enter a description...',
    maxLength: 500,
    order: 2,
  } as StringFieldConfig,

  enabled: {
    name: 'enabled',
    label: 'Enabled',
    type: 'boolean',
    defaultValue: true,
    order: 3,
  } as BooleanFieldConfig,

  tags: {
    name: 'tags',
    label: 'Tags',
    type: 'array',
    itemSchema: {
      name: 'tag',
      label: 'Tag',
      type: 'text',
      maxLength: 50,
    } as StringFieldConfig,
    minItems: 0,
    maxItems: 10,
    order: 4,
  } as ArrayFieldConfig,
} as const;

/**
 * Network-related fields for HTTP requests and API integrations.
 */
const network = {
  url: {
    name: 'url',
    label: 'field.network.url.label',
    type: 'url',
    required: true,
    placeholder: 'field.network.url.placeholder',
    description: 'field.network.url.description',
    order: 10,
  } as StringFieldConfig,

  method: {
    name: 'method',
    label: 'field.network.method.label',
    type: 'select',
    required: true,
    options: [
      { value: 'GET', label: 'GET' },
      { value: 'POST', label: 'POST' },
      { value: 'PUT', label: 'PUT' },
      { value: 'PATCH', label: 'PATCH' },
      { value: 'DELETE', label: 'DELETE' },
    ],
    defaultValue: 'GET',
    order: 11,
  } as SelectFieldConfig,

  headers: {
    name: 'headers',
    label: 'field.network.headers.label',
    type: 'array',
    itemSchema: {
      name: 'header',
      label: 'field.network.header.label',
      type: 'nested-form',
      fields: [
        {
          name: 'key',
          label: 'field.network.headerKey.label',
          type: 'text',
          required: true,
          placeholder: 'field.network.headerKey.placeholder',
        } as StringFieldConfig,
        {
          name: 'value',
          label: 'field.network.headerValue.label',
          type: 'text',
          required: true,
          placeholder: 'field.network.headerValue.placeholder',
        } as StringFieldConfig,
      ],
    } as NestedFormFieldConfig,
    minItems: 0,
    maxItems: 20,
    order: 12,
  } as ArrayFieldConfig,

  timeout: {
    name: 'timeout',
    label: 'field.network.timeout.label',
    type: 'number',
    min: 1000,
    max: 300000,
    step: 1000,
    defaultValue: 30000,
    description: 'field.network.timeout.description',
    order: 13,
  } as NumberFieldConfig,

  retries: {
    name: 'retries',
    label: 'field.network.retries.label',
    type: 'number',
    min: 0,
    max: 10,
    step: 1,
    defaultValue: 3,
    order: 14,
  } as NumberFieldConfig,

  queryParameters: {
    name: 'queryParameters',
    label: 'field.network.queryParameters.label',
    type: 'array',
    itemSchema: {
      name: 'param',
      label: 'field.network.param.label',
      type: 'nested-form',
      fields: [
        {
          name: 'key',
          label: 'field.network.paramKey.label',
          type: 'text',
          required: true,
        } as StringFieldConfig,
        {
          name: 'value',
          label: 'field.network.paramValue.label',
          type: 'text',
          required: true,
        } as StringFieldConfig,
      ],
    } as NestedFormFieldConfig,
    minItems: 0,
    maxItems: 50,
    order: 15,
  } as ArrayFieldConfig,
} as const;

/**
 * Authentication-related fields.
 */
const auth = {
  authType: {
    name: 'authType',
    label: 'field.auth.authType.label',
    type: 'select',
    options: [
      { value: 'none', label: 'field.auth.authType.none' },
      { value: 'apiKey', label: 'field.auth.authType.apiKey' },
      { value: 'bearer', label: 'field.auth.authType.bearer' },
      { value: 'basic', label: 'field.auth.authType.basic' },
      { value: 'oauth2', label: 'field.auth.authType.oauth2' },
    ],
    defaultValue: 'none',
    order: 20,
  } as SelectFieldConfig,

  apiKey: {
    name: 'apiKey',
    label: 'field.auth.apiKey.label',
    type: 'password',
    sensitive: true,
    placeholder: 'field.auth.apiKey.placeholder',
    description: 'field.auth.apiKey.description',
    order: 21,
  } as StringFieldConfig,

  bearerToken: {
    name: 'bearerToken',
    label: 'field.auth.bearerToken.label',
    type: 'password',
    sensitive: true,
    placeholder: 'field.auth.bearerToken.placeholder',
    order: 22,
  } as StringFieldConfig,

  basicAuth: {
    name: 'basicAuth',
    label: 'field.auth.basicAuth.label',
    type: 'nested-form',
    fields: [
      {
        name: 'username',
        label: 'field.auth.username.label',
        type: 'text',
        required: true,
      } as StringFieldConfig,
      {
        name: 'password',
        label: 'field.auth.password.label',
        type: 'password',
        sensitive: true,
        required: true,
      } as StringFieldConfig,
    ],
    order: 23,
  } as NestedFormFieldConfig,

  oauthConfig: {
    name: 'oauthConfig',
    label: 'field.auth.oauthConfig.label',
    type: 'nested-form',
    fields: [
      {
        name: 'clientId',
        label: 'field.auth.clientId.label',
        type: 'text',
        required: true,
      } as StringFieldConfig,
      {
        name: 'clientSecret',
        label: 'field.auth.clientSecret.label',
        type: 'password',
        sensitive: true,
        required: true,
      } as StringFieldConfig,
      {
        name: 'tokenUrl',
        label: 'field.auth.tokenUrl.label',
        type: 'url',
        required: true,
      } as StringFieldConfig,
      {
        name: 'scopes',
        label: 'field.auth.scopes.label',
        type: 'text',
        placeholder: 'field.auth.scopes.placeholder',
      } as StringFieldConfig,
    ],
    order: 24,
  } as NestedFormFieldConfig,
} as const;

/**
 * Email-related fields.
 */
const email = {
  recipients: {
    name: 'recipients',
    label: 'Recipients',
    type: 'array',
    itemSchema: {
      name: 'recipient',
      label: 'Recipient',
      type: 'email',
      required: true,
    } as StringFieldConfig,
    minItems: 1,
    maxItems: 50,
    order: 30,
  } as ArrayFieldConfig,

  ccRecipients: {
    name: 'ccRecipients',
    label: 'CC Recipients',
    type: 'array',
    itemSchema: {
      name: 'ccRecipient',
      label: 'CC Recipient',
      type: 'email',
    } as StringFieldConfig,
    minItems: 0,
    maxItems: 20,
    order: 31,
  } as ArrayFieldConfig,

  subject: {
    name: 'subject',
    label: 'Subject',
    type: 'text',
    required: true,
    placeholder: 'Enter email subject...',
    maxLength: 200,
    order: 32,
  } as StringFieldConfig,

  body: {
    name: 'body',
    label: 'Body',
    type: 'textarea',
    required: true,
    placeholder: 'Enter email body...',
    maxLength: 10000,
    order: 33,
  } as StringFieldConfig,

  template: {
    name: 'template',
    label: 'Template',
    type: 'select',
    options: [],
    searchable: true,
    description: 'Select an email template',
    order: 34,
  } as SelectFieldConfig,
} as const;

/**
 * Database-related fields.
 */
const database = {
  connectionString: {
    name: 'connectionString',
    label: 'field.database.connectionString.label',
    type: 'password',
    sensitive: true,
    required: true,
    placeholder: 'field.database.connectionString.placeholder',
    description: 'field.database.connectionString.description',
    order: 40,
  } as StringFieldConfig,

  query: {
    name: 'query',
    label: 'field.database.query.label',
    type: 'code',
    language: 'sql',
    lineNumbers: true,
    required: true,
    order: 41,
  } as const,

  queryType: {
    name: 'queryType',
    label: 'field.database.queryType.label',
    type: 'select',
    options: [
      { value: 'select', label: 'field.database.queryType.select' },
      { value: 'insert', label: 'field.database.queryType.insert' },
      { value: 'update', label: 'field.database.queryType.update' },
      { value: 'delete', label: 'field.database.queryType.delete' },
    ],
    defaultValue: 'select',
    order: 42,
  } as SelectFieldConfig,

  parameters: {
    name: 'parameters',
    label: 'field.database.parameters.label',
    type: 'array',
    itemSchema: {
      name: 'parameter',
      label: 'field.database.parameter.label',
      type: 'nested-form',
      fields: [
        {
          name: 'name',
          label: 'field.database.paramName.label',
          type: 'text',
          required: true,
        } as StringFieldConfig,
        {
          name: 'value',
          label: 'field.database.paramValue.label',
          type: 'text',
          required: true,
        } as StringFieldConfig,
        {
          name: 'type',
          label: 'field.database.paramType.label',
          type: 'select',
          options: [
            { value: 'string', label: 'String' },
            { value: 'number', label: 'Number' },
            { value: 'boolean', label: 'Boolean' },
            { value: 'date', label: 'Date' },
          ],
          defaultValue: 'string',
        } as SelectFieldConfig,
      ],
    } as NestedFormFieldConfig,
    minItems: 0,
    maxItems: 50,
    order: 43,
  } as ArrayFieldConfig,
} as const;

/**
 * Notification-related fields.
 */
const notification = {
  channel: {
    name: 'channel',
    label: 'field.notification.channel.label',
    type: 'select',
    options: [
      { value: 'slack', label: 'Slack' },
      { value: 'teams', label: 'Microsoft Teams' },
      { value: 'discord', label: 'Discord' },
      { value: 'webhook', label: 'Webhook' },
    ],
    required: true,
    order: 50,
  } as SelectFieldConfig,

  recipients: {
    name: 'recipients',
    label: 'field.notification.recipients.label',
    type: 'array',
    itemSchema: {
      name: 'recipient',
      label: 'field.notification.recipient.label',
      type: 'text',
      placeholder: 'field.notification.recipient.placeholder',
    } as StringFieldConfig,
    minItems: 1,
    maxItems: 100,
    order: 51,
  } as ArrayFieldConfig,

  messageTemplate: {
    name: 'messageTemplate',
    label: 'field.notification.messageTemplate.label',
    type: 'textarea',
    required: true,
    placeholder: 'field.notification.messageTemplate.placeholder',
    description: 'field.notification.messageTemplate.description',
    maxLength: 4000,
    order: 52,
  } as StringFieldConfig,

  mentions: {
    name: 'mentions',
    label: 'field.notification.mentions.label',
    type: 'array',
    itemSchema: {
      name: 'mention',
      label: 'field.notification.mention.label',
      type: 'text',
    } as StringFieldConfig,
    minItems: 0,
    maxItems: 20,
    order: 53,
  } as ArrayFieldConfig,
} as const;

/**
 * Condition-related fields for logic nodes.
 */
const condition = {
  operator: {
    name: 'operator',
    label: 'field.condition.operator.label',
    type: 'select',
    options: [
      { value: 'eq', label: 'field.condition.operator.eq' },
      { value: 'neq', label: 'field.condition.operator.neq' },
      { value: 'gt', label: 'field.condition.operator.gt' },
      { value: 'gte', label: 'field.condition.operator.gte' },
      { value: 'lt', label: 'field.condition.operator.lt' },
      { value: 'lte', label: 'field.condition.operator.lte' },
      { value: 'contains', label: 'field.condition.operator.contains' },
      { value: 'startsWith', label: 'field.condition.operator.startsWith' },
      { value: 'endsWith', label: 'field.condition.operator.endsWith' },
      { value: 'matches', label: 'field.condition.operator.matches' },
      { value: 'isEmpty', label: 'field.condition.operator.isEmpty' },
      { value: 'isNotEmpty', label: 'field.condition.operator.isNotEmpty' },
    ],
    required: true,
    order: 60,
  } as SelectFieldConfig,

  leftOperand: {
    name: 'leftOperand',
    label: 'field.condition.leftOperand.label',
    type: 'text',
    required: true,
    placeholder: 'field.condition.leftOperand.placeholder',
    description: 'field.condition.leftOperand.description',
    order: 61,
  } as StringFieldConfig,

  rightOperand: {
    name: 'rightOperand',
    label: 'field.condition.rightOperand.label',
    type: 'text',
    placeholder: 'field.condition.rightOperand.placeholder',
    order: 62,
  } as StringFieldConfig,
} as const;

/**
 * Transform-related fields for data transformation nodes.
 */
const transform = {
  inputMapping: {
    name: 'inputMapping',
    label: 'field.transform.inputMapping.label',
    type: 'code',
    language: 'json',
    lineNumbers: true,
    placeholder: 'field.transform.inputMapping.placeholder',
    description: 'field.transform.inputMapping.description',
    order: 70,
  } as const,

  outputMapping: {
    name: 'outputMapping',
    label: 'field.transform.outputMapping.label',
    type: 'code',
    language: 'json',
    lineNumbers: true,
    placeholder: 'field.transform.outputMapping.placeholder',
    order: 71,
  } as const,

  transformFunction: {
    name: 'transformFunction',
    label: 'field.transform.function.label',
    type: 'code',
    language: 'javascript',
    lineNumbers: true,
    description: 'field.transform.function.description',
    order: 72,
  } as const,

  schema: {
    name: 'schema',
    label: 'field.transform.schema.label',
    type: 'code',
    language: 'json',
    lineNumbers: true,
    description: 'field.transform.schema.description',
    order: 73,
  } as const,
} as const;

/**
 * Complete Field Library organized by category.
 */
export const FIELD_LIBRARY = {
  common,
  network,
  auth,
  email,
  database,
  notification,
  condition,
  transform,
} as const;

/**
 * Helper function to use a field from the library with optional overrides.
 *
 * @param base - Base field configuration from FIELD_LIBRARY
 * @param overrides - Optional property overrides
 * @returns Merged field configuration
 *
 * @example
 * ```typescript
 * const customUrl = useField(FIELD_LIBRARY.network.url, {
 *   label: 'field.custom.apiEndpoint.label',
 *   required: false,
 * });
 * ```
 */
export function useField<T extends RegistryFieldConfig>(base: T, overrides?: Partial<T>): T {
  if (!overrides) {
    return base;
  }
  return { ...base, ...overrides };
}

/**
 * Type for accessing field library categories.
 */
export type FieldLibraryCategory = keyof typeof FIELD_LIBRARY;

/**
 * Type for accessing fields within a category.
 */
export type FieldLibraryField<C extends FieldLibraryCategory> = keyof (typeof FIELD_LIBRARY)[C];

/**
 * Field Configuration Types for Node Form Registry
 *
 * This module defines the discriminated union types for form field configurations.
 * Each field type has specific properties that control rendering and validation.
 */

/**
 * All supported field types in the node form system.
 * Each type maps to a specific renderer component.
 *
 * The first 15 types align 1:1 with the backend FieldType enum
 * (backend/src/nodes/domain/models.py). Additional types are
 * presentation-only variants used for richer form rendering.
 */
export type FieldType =
  // --- Backend-aligned types (stored in node definitions) ---
  | 'text'
  | 'textarea'
  | 'number'
  | 'select'
  | 'multiselect'
  | 'checkbox'
  | 'slider'
  | 'color'
  | 'file'
  | 'json'
  | 'code'
  | 'variable'
  | 'group'
  | 'conditional'
  | 'keyvalue'
  // --- Presentation-only variants (not in backend enum) ---
  | 'boolean'
  | 'email'
  | 'password'
  | 'url'
  | 'radio'
  | 'array'
  | 'nested-form'
  | 'date'
  | 'time'
  | 'datetime';

/**
 * Option for select and multiselect fields.
 */
export interface FieldOption {
  /** The value stored when this option is selected */
  value: string | number;
  /** Display label (i18n key) */
  label: string;
  /** Whether this option is disabled */
  disabled?: boolean;
}

/**
 * Base configuration shared by all field types.
 */
export interface BaseFieldConfig {
  /** Unique field identifier within the form */
  name: string;
  /** Display label (i18n key) */
  label: string;
  /** Field type discriminator */
  type: FieldType;
  /** Help text description (i18n key) */
  description?: string;
  /** Whether the field is required */
  required?: boolean;
  /** Display order (lower numbers appear first) */
  order?: number;
  /** Whether the field is hidden from the form */
  hidden?: boolean;
  /** Conditional visibility function */
  visibleWhen?: (values: Record<string, unknown>) => boolean;
  /** Placeholder text (i18n key) */
  placeholder?: string;
  /** Default value for new forms */
  defaultValue?: unknown;
  /** Whether the field contains sensitive data (passwords, API keys) */
  sensitive?: boolean;
  /** Custom serialization function for storage */
  serialize?: (value: unknown) => string;
  /** Custom deserialization function for loading */
  deserialize?: (value: string) => unknown;
}

/**
 * Text-based field configuration.
 * Supports text, email, password, url, and textarea types.
 */
export interface TextFieldConfig extends BaseFieldConfig {
  type: 'text' | 'email' | 'password' | 'url' | 'textarea';
  /** Minimum character length */
  minLength?: number;
  /** Maximum character length */
  maxLength?: number;
  /** Regex pattern for validation */
  pattern?: string;
  /** Default value */
  defaultValue?: string;
}

/**
 * @deprecated Use TextFieldConfig instead. Alias retained for backward compat.
 */
export type StringFieldConfig = TextFieldConfig;

/**
 * Number field configuration.
 */
export interface NumberFieldConfig extends BaseFieldConfig {
  type: 'number';
  /** Minimum allowed value */
  min?: number;
  /** Maximum allowed value */
  max?: number;
  /** Step increment for input controls */
  step?: number;
  /** Whether to enforce integer values only */
  integer?: boolean;
  /** Default value */
  defaultValue?: number;
}

/**
 * Boolean field configuration.
 * Renders as switch or checkbox.
 */
export interface BooleanFieldConfig extends BaseFieldConfig {
  type: 'boolean' | 'checkbox';
  /** Default value */
  defaultValue?: boolean;
}

/**
 * Select field configuration.
 * Supports single and multi-select with static or async options.
 */
export interface SelectFieldConfig extends BaseFieldConfig {
  type: 'select' | 'multiselect' | 'radio';
  /** Static options array or async loader function */
  options: FieldOption[] | ((formValues: Record<string, unknown>) => Promise<FieldOption[]>);
  /** Whether the select supports search/filtering */
  searchable?: boolean;
  /** Default value (string for select, string[] for multiselect) */
  defaultValue?: string | string[];
  /** Source for dynamic options: "catalog", "api:/path", or "dynamic:fieldName" */
  optionsSource?: string;
  /** Parent field name whose value determines available options */
  dependsOn?: string;
}

/**
 * Array field configuration.
 * Renders as repeatable field groups with add/remove/reorder.
 */
export interface ArrayFieldConfig extends BaseFieldConfig {
  type: 'array';
  /** Schema for each item in the array */
  itemSchema: FieldConfig;
  /** Minimum number of items */
  minItems?: number;
  /** Maximum number of items */
  maxItems?: number;
  /** Default value */
  defaultValue?: unknown[];
}

/**
 * Nested form field configuration.
 * Renders as a collapsible section with nested fields.
 */
export interface NestedFormFieldConfig extends BaseFieldConfig {
  type: 'nested-form';
  /** Array of field configurations for the nested form */
  fields: FieldConfig[];
  /** Default value */
  defaultValue?: Record<string, unknown>;
}

/**
 * Code editor field configuration.
 * Renders with syntax highlighting and optional line numbers.
 */
export interface CodeFieldConfig extends BaseFieldConfig {
  type: 'code';
  /** Programming language for syntax highlighting */
  language: 'json' | 'sql' | 'javascript' | 'yaml' | 'python' | 'html' | 'css';
  /** Whether to show line numbers */
  lineNumbers?: boolean;
  /** Default value */
  defaultValue?: string;
}

/**
 * Slider field configuration.
 * Renders as a range slider with min/max/step.
 */
export interface SliderFieldConfig extends BaseFieldConfig {
  type: 'slider';
  /** Minimum value */
  min?: number;
  /** Maximum value */
  max?: number;
  /** Step increment */
  step?: number;
  /** Default value */
  defaultValue?: number;
}

/**
 * JSON field configuration.
 * Renders as a JSON editor (code editor with JSON syntax).
 */
export interface JsonFieldConfig extends BaseFieldConfig {
  type: 'json';
  /** Default value */
  defaultValue?: string;
}

/**
 * Variable field configuration.
 * Text field with variable picker/autocomplete for pipeline variables.
 */
export interface VariableFieldConfig extends BaseFieldConfig {
  type: 'variable';
  /** Default value */
  defaultValue?: string;
}

/**
 * Key-value field configuration.
 * Renders as a dynamic list of key-value pairs.
 */
export interface KeyValueFieldConfig extends BaseFieldConfig {
  type: 'keyvalue';
  /** Default value */
  defaultValue?: Record<string, string>;
}

/**
 * Group field configuration.
 * Container for nested child fields (matches backend GroupField).
 */
export interface GroupFieldConfig extends BaseFieldConfig {
  type: 'group';
  /** Child field configurations */
  fields: FieldConfig[];
  /** Default value */
  defaultValue?: Record<string, unknown>;
}

/**
 * Conditional field configuration.
 * Shows different fields based on a condition (matches backend ConditionalField).
 */
export interface ConditionalFieldConfig extends BaseFieldConfig {
  type: 'conditional';
  /** Condition to evaluate */
  condition: Record<string, unknown>;
  /** Fields shown when condition is true */
  thenFields: FieldConfig[];
  /** Fields shown when condition is false */
  elseFields: FieldConfig[];
  /** Default value */
  defaultValue?: Record<string, unknown>;
}

/**
 * Date/time field configuration.
 */
export interface DateTimeFieldConfig extends BaseFieldConfig {
  type: 'date' | 'time' | 'datetime';
  /** Default value (ISO string) */
  defaultValue?: string;
}

/**
 * Color picker field configuration.
 */
export interface ColorFieldConfig extends BaseFieldConfig {
  type: 'color';
  /** Default value (hex color) */
  defaultValue?: string;
}

/**
 * File upload field configuration.
 */
export interface FileFieldConfig extends BaseFieldConfig {
  type: 'file';
  /** Accepted file types (MIME types or extensions) */
  accept?: string[];
  /** Maximum file size in bytes */
  maxSize?: number;
  /** Whether multiple files can be selected */
  multiple?: boolean;
  /** Default value */
  defaultValue?: string | string[];
}

/**
 * Discriminated union of all field configuration types.
 * Use this type when defining fields in node form definitions.
 */
export type FieldConfig =
  | TextFieldConfig
  | NumberFieldConfig
  | BooleanFieldConfig
  | SelectFieldConfig
  | ArrayFieldConfig
  | NestedFormFieldConfig
  | CodeFieldConfig
  | SliderFieldConfig
  | JsonFieldConfig
  | VariableFieldConfig
  | KeyValueFieldConfig
  | GroupFieldConfig
  | ConditionalFieldConfig
  | DateTimeFieldConfig
  | ColorFieldConfig
  | FileFieldConfig;

/**
 * Type guard to check if a field config is a text-based field.
 */
export function isStringField(config: FieldConfig): config is TextFieldConfig {
  return ['text', 'email', 'password', 'url', 'textarea'].includes(config.type);
}

/** Alias for isStringField — prefer this name going forward. */
export const isTextField = isStringField;

/**
 * Type guard to check if a field config is a select-based field.
 */
export function isSelectField(config: FieldConfig): config is SelectFieldConfig {
  return ['select', 'multiselect', 'radio'].includes(config.type);
}

/**
 * Type guard to check if a field has async options.
 */
export function hasAsyncOptions(config: FieldConfig): config is SelectFieldConfig & {
  options: (formValues: Record<string, unknown>) => Promise<FieldOption[]>;
} {
  return isSelectField(config) && typeof config.options === 'function';
}

/**
 * Type guard to check if a field config is an array field.
 */
export function isArrayField(config: FieldConfig): config is ArrayFieldConfig {
  return config.type === 'array';
}

/**
 * Type guard to check if a field config is a nested form field.
 */
export function isNestedFormField(config: FieldConfig): config is NestedFormFieldConfig {
  return config.type === 'nested-form';
}

/**
 * Type guard to check if a field config is a code field.
 */
export function isCodeField(config: FieldConfig): config is CodeFieldConfig {
  return config.type === 'code';
}

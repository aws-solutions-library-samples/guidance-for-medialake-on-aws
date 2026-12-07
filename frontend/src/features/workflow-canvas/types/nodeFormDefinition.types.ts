/**
 * Node Form Definition Types for Node Form Registry
 *
 * This module defines the structure for node form definitions,
 * including metadata, fields, validation, and version management.
 */

import type { z } from 'zod';
import type { FieldConfig } from './fieldConfig.types';

/**
 * Node categories for organizing nodes in the palette.
 */
export type NodeCategory =
  'trigger' | 'action' | 'condition' | 'transform' | 'integration' | 'flow';

/**
 * Media types for connection compatibility.
 */
export type MediaType = 'video' | 'audio' | 'image' | 'text' | 'data' | 'any';

/**
 * Form layout options.
 */
export type FormLayoutType = 'vertical' | 'horizontal' | 'tabs';

/**
 * Form section configuration for organized layouts.
 */
export interface FormSection {
  /** Unique section identifier */
  id: string;
  /** Section label (i18n key) */
  label: string;
  /** Field names to include in this section */
  fields: string[];
  /** Whether the section is collapsible */
  collapsible?: boolean;
  /** Whether the section is collapsed by default */
  defaultCollapsed?: boolean;
}

/**
 * Form layout configuration.
 * Can be a simple string for basic layouts or an object for complex layouts.
 */
export type FormLayout =
  | FormLayoutType
  | {
      /** Layout type */
      type: FormLayoutType;
      /** Sections for organizing fields */
      sections?: FormSection[];
    };

/**
 * Connection specification for node inputs/outputs.
 */
export interface ConnectionSpec {
  /** Allowed media types for this connection */
  type: MediaType[];
}

/**
 * Node connection configuration.
 */
export interface NodeConnections {
  /** Incoming connection specification */
  incoming?: ConnectionSpec;
  /** Outgoing connection specification */
  outgoing?: ConnectionSpec;
}

/**
 * Node configuration limits.
 */
export interface NodeConfig {
  /** Minimum number of inputs */
  minInputs?: number;
  /** Maximum number of inputs */
  maxInputs?: number;
  /** Minimum number of outputs */
  minOutputs?: number;
  /** Maximum number of outputs */
  maxOutputs?: number;
}

/**
 * Migration configuration for upgrading between versions.
 */
export interface MigrationConfig {
  /** Source version to migrate from */
  version: string;
  /** Transform function to convert old config to new format */
  transform: (config: Record<string, unknown>) => Record<string, unknown>;
  /** Whether migration can be applied automatically */
  automatic?: boolean;
}

/**
 * Version alias configuration for environment management.
 */
export type VersionAlias = 'latest' | 'production' | 'staging';

/**
 * Version deployment metadata.
 */
export interface VersionMetadata {
  /** When this version was deployed */
  deployedAt?: Date;
  /** Who deployed this version */
  deployedBy?: string;
  /** Version aliases pointing to this version */
  aliases?: VersionAlias[];
}

/**
 * Complete node form definition.
 * This is the primary interface for defining node configuration forms.
 */
export interface NodeFormDefinition {
  // Required Metadata

  /** Unique identifier for the node type (kebab-case) */
  id: string;

  /** Semantic version string (e.g., "v1.0.0") */
  version: string;

  /** Display label (i18n key) */
  label: string;

  /** Description text (i18n key) */
  description: string;

  /** Node category for palette organization */
  category: NodeCategory;

  // Visual Properties

  /** Icon name (from icon library) */
  icon?: string;

  /** Primary color (hex or CSS color) */
  color?: string;

  // Field Configuration

  /** Common fields shared across nodes (name, description, enabled) */
  commonFields?: FieldConfig[];

  /** Node-specific fields */
  uniqueFields: FieldConfig[];

  // Validation

  /**
   * Zod validation schema or factory function.
   * If a function, it receives the current form values for dynamic validation.
   */
  validationSchema?: z.ZodObject<z.ZodRawShape> | (() => z.ZodObject<z.ZodRawShape>);

  // Default Values

  /** Default values for new node initialization */
  defaultValues?: Record<string, unknown>;

  // Layout

  /** Form layout style */
  formLayout?: FormLayout;

  // Version Management

  /** Whether this version is deprecated */
  deprecatedVersion?: boolean;

  /** Deprecation message (i18n key) */
  deprecationMessage?: string;

  /** Migration configuration from previous version */
  migrationFrom?: MigrationConfig;

  /** Version deployment metadata */
  versionMetadata?: VersionMetadata;

  // Connections

  /** Input/output connection configuration */
  connections?: NodeConnections;

  /** Node configuration limits */
  config?: NodeConfig;
}

/**
 * Registry structure: nodeId -> version -> definition
 */
export type NodeRegistry = Record<string, Record<string, NodeFormDefinition>>;

/**
 * Simplified node info for palette display.
 */
export interface NodePaletteItem {
  /** Node type ID */
  id: string;
  /** Latest version */
  version: string;
  /** Display label (resolved i18n) */
  label: string;
  /** Description (resolved i18n) */
  description: string;
  /** Category */
  category: NodeCategory;
  /** Icon name */
  icon?: string;
  /** Color */
  color?: string;
  /** Whether the node is deprecated */
  deprecated?: boolean;
}

/**
 * Type guard to check if a definition has migration config.
 */
export function hasMigration(
  def: NodeFormDefinition
): def is NodeFormDefinition & { migrationFrom: MigrationConfig } {
  return def.migrationFrom !== undefined;
}

/**
 * Type guard to check if a definition is deprecated.
 */
export function isDeprecated(def: NodeFormDefinition): boolean {
  return def.deprecatedVersion === true;
}

/**
 * Type guard to check if a definition has validation schema.
 */
export function hasValidationSchema(def: NodeFormDefinition): def is NodeFormDefinition & {
  validationSchema: z.ZodObject<z.ZodRawShape> | (() => z.ZodObject<z.ZodRawShape>);
} {
  return def.validationSchema !== undefined;
}

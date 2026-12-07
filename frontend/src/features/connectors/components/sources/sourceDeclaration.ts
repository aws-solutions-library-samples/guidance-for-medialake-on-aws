/**
 * What a connector type declares about its sources, and the form fields it yields.
 */

import { formParameters, type NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import type { ConnectorDeclaration } from '../../types';

/** The part of a declaration a source's settings need. */
export type SourceDeclaration = Pick<
  ConnectorDeclaration,
  'sourceParameters' | 'sourceConfigSchema' | 'sourceDefaults'
>;

/** The declared source parameters a form can show; empty when the type declares none. */
export function sourceFormParameters(
  declaration: SourceDeclaration | null | undefined
): NodeFieldDescriptor[] {
  return formParameters(declaration?.sourceParameters);
}

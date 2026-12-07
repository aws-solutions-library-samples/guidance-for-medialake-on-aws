/**
 * Whether an integration can bind to a field with these constraints — the same
 * checks the deploy makes (`resolve_bindings` in
 * backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py): a
 * different provider is refused (INTEGRATION_PROVIDER_MISMATCH) but an
 * integration with no provider is accepted, and an auth method outside the
 * field's list is refused. An item that does not carry its auth method is kept.
 */
export function isEligible(
  item: { provider?: string | null; authMethod?: string | null; nodeTypes?: string[] | null },
  provider: string,
  authMethods: readonly string[] | null | undefined,
  nodeType?: string | null,
  requireNodeType = false
): boolean {
  if (provider && item.provider && item.provider !== provider) return false;
  // Mirrors the deploy's node-type rule (INTEGRATION_NOT_FOR_NODE_TYPE): an
  // integration that lists node types may be bound only by those, and a
  // node-type-scoped field needs one that lists its node type.
  const classified = item.nodeTypes ?? [];
  if (classified.length > 0 && (!nodeType || !classified.includes(nodeType))) return false;
  if (requireNodeType && classified.length === 0) return false;
  if (authMethods && authMethods.length > 0 && item.authMethod) {
    return authMethods.includes(item.authMethod);
  }
  return true;
}

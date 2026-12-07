// Two-lens execution authorization.
//
// These policies are provisioned into the MediaLake AVP policy store by
// infra/stacks/authorization_stack.py. They express the two-lens rule that the
// pure model in domain/authorization.py mirrors and that pipelines/avp_gateway
// evaluates at request time. Tenant isolation is enforced separately as a
// mandatory condition on every policy (principal.tenant_id == resource.tenant_id).

// --- Visibility: read an Execution via its PIPELINE (the FULL lens) ---
// A viewer who can read the execution's pipeline can read the execution.
permit (
    principal,
    action == MediaLake::Action::"read",
    resource is MediaLake::Execution
)
when {
    principal.tenant_id == resource.tenant_id &&
    resource.pipeline in principal.readable_pipelines
};

// --- Visibility: read an Execution via a SUBJECT ASSET (the ASSET lens) ---
// A viewer who can read at least one of the execution's subject assets can
// read the execution (restricted projection applied in code — Cedar grants
// visibility; the lens/field-stripping is enforced server-side).
permit (
    principal,
    action == MediaLake::Action::"read",
    resource is MediaLake::Execution
)
when {
    principal.tenant_id == resource.tenant_id &&
    resource.subject_assets.containsAny(principal.readable_assets)
};

// --- Re-drive/abort requires an explicit operator permission + pipeline read ---
permit (
    principal,
    action == MediaLake::Action::"redrive",
    resource is MediaLake::Execution
)
when {
    principal.tenant_id == resource.tenant_id &&
    resource.pipeline in principal.readable_pipelines &&
    principal has can_redrive && principal.can_redrive == true
};

// --- Forbid overrides everything: cross-tenant access is always denied ---
forbid (
    principal,
    action,
    resource is MediaLake::Execution
)
when {
    principal.tenant_id != resource.tenant_id
};

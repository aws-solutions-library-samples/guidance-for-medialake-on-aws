"""Central, pure helpers for pipeline-node runtime and middleware-layer resolution.

This module is the single source of truth for mapping a Lambda runtime
string to the correct middleware layer ARNs. It is intentionally
dependency-free (no boto3, no AWS imports) so that it can be unit-tested
in isolation and imported by any part of the pipelines backend.

The deploy handler's ``_layer_arns_for_runtime`` becomes a thin wrapper
that resolves ARNs from the environment and delegates here.

It is also where the **five-layer ceiling** is enforced.
A node may declare layers in its manifest, and the sum of platform middleware plus
declared layers has to fit in Lambda's hard limit of five per function. Overflow
**raises** here rather than truncating, which is the whole point of putting the
check in a pure module: a silently dropped layer is an ``ImportError`` at first
invocation, in a node that deployed cleanly and reports healthy.
"""

from __future__ import annotations

# Lambda's hard ceiling on layers per function. Exceeding it is an
# InvalidParameterValueException at CreateFunction, not a soft limit.
MAX_LAYERS_PER_FUNCTION = 5


class LayerBudgetExceededError(ValueError):
    """A node's total layer count exceeds Lambda's five-per-function ceiling.

    Raised, never absorbed. The alternative — attaching the first five and
    dropping the rest — produces a function that CreateFunction accepts and that
    fails on its first import, with nothing in the deploy log to explain why. The
    error names the node and every layer involved so the fix is obvious.
    """


class LayerResolutionError(ValueError):
    """A declared layer name has no resolvable ARN.

    Also raised rather than skipped. A missing ARN parameter means the layer was
    never built, or the name is misspelled, or the layer stack has not deployed —
    all three are deployment faults, and all three produce the same runtime
    symptom (``ImportError``) if the layer is quietly omitted instead.
    """


def middleware_layer_arns(
    runtime: str,
    *,
    python_layer_arn: str,
    js_layer_arn: str,
    shared_utils_layer_arn: str,
    powertools_layer_arn: str = "",
    node_layer_arns: list[str] | None = None,
    node_type: str = "",
) -> list[str]:
    """Return the layer ARNs to attach for *runtime*, middleware first.

    Mapping rules:

    * **Node.js** runtimes (``nodejs*``) → ``[js_layer_arn]`` when
      non-empty; empty list otherwise. (JS nodes bundle their own deps via
      esbuild, so they do not get the Python Powertools layer.)
    * **Python** runtimes (``python*``) → ``[python_layer_arn,
      shared_utils_layer_arn, powertools_layer_arn]`` with empty strings
      filtered out. Every Python node Lambda gets the AWS-managed Lambda
      Powertools layer by default (Powertools is never bundled into a node
      artifact or a custom layer — it is the AWS-published managed layer).
    * **Unknown** runtimes → ``[]`` (no layers attached so the Lambda
      still deploys; the node author is responsible for bundling deps).

    ``node_layer_arns`` (the resolved ARNs of the node's manifest-declared
    ``layers``) are appended AFTER the middleware. Order matters to Lambda: later
    layers win on a path collision, so a node-declared layer shadowing a middleware
    module would be the node's own doing and visible in the ordering rather than an
    accident of resolution order.

    Args:
        runtime: Lambda runtime string, e.g. ``"python3.13"`` or
            ``"nodejs24.x"``.
        python_layer_arn: ARN of the Python node-middleware layer. Pass
            an empty string when not available.
        js_layer_arn: ARN of the JS node-middleware layer. Pass an empty
            string when not available.
        shared_utils_layer_arn: ARN of the shared-utilities layer. Pass
            an empty string when not available.
        powertools_layer_arn: ARN of the AWS-managed Lambda Powertools
            (Python) layer. Pass an empty string when not available.
        node_layer_arns: Resolved ARNs for the node's declared layers. An empty
            string anywhere in this list is a resolution failure, not an absent
            optional layer, and raises.
        node_type: Node type, used only to make the error messages actionable.

    Returns:
        A list of layer ARNs (possibly empty) with no empty strings.

    Raises:
        LayerResolutionError: a declared layer resolved to an empty ARN.
        LayerBudgetExceededError: the total exceeds five.
    """
    if runtime.startswith("nodejs"):
        middleware = [js_layer_arn] if js_layer_arn else []
    elif runtime.startswith("python"):
        middleware = [
            arn for arn in (python_layer_arn, shared_utils_layer_arn, powertools_layer_arn) if arn
        ]
    else:
        middleware = []

    declared = list(node_layer_arns or [])
    if not declared:
        return middleware

    # An empty entry means "the caller could not resolve this name". Treating it
    # as an optional layer to skip is exactly the silent drop this module exists
    # to prevent — the node deploys and fails on import.
    if any(not arn for arn in declared):
        raise LayerResolutionError(
            f"node {node_type or '<unknown>'} declares a layer whose ARN could not be "
            f"resolved (resolved list: {declared}). The layer is either not built yet, "
            "misspelled in the manifest, its SSM ARN parameter is missing, or the "
            "provisioner role is not permitted to READ that parameter — the resolver "
            "treats an AccessDenied as unresolved, so check the deploy worker's log for a "
            "'Could not resolve node layer ARN' warning, which carries the real cause. "
            "Refusing to deploy without it rather than attaching nothing and failing at "
            "first import."
        )

    # A node-declared layer that duplicates a middleware ARN would burn a slot for
    # nothing; dedupe while preserving order so the budget check sees the real
    # count Lambda will see.
    combined: list[str] = list(middleware)
    for arn in declared:
        if arn not in combined:
            combined.append(arn)

    if len(combined) > MAX_LAYERS_PER_FUNCTION:
        raise LayerBudgetExceededError(
            f"node {node_type or '<unknown>'} would attach {len(combined)} layers, exceeding "
            f"Lambda's ceiling of {MAX_LAYERS_PER_FUNCTION} per function. "
            f"Platform middleware: {middleware}. Declared: {declared}. "
            "Reduce the manifest's `layers` list — a node may declare at most "
            f"{MAX_LAYERS_PER_FUNCTION - len(middleware)} here."
        )
    return combined

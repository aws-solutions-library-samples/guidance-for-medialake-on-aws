"""Runtime resolution of ``{{nodes.*}}`` config variables.

``{{prev.*}}`` is deliberately NOT supported. It meant ``input_sources[0]`` — "whichever
inbound edge the compiler ordered first" — which is the same positional-guess bug as
picking an entry node by array position, except institutionalised as a feature. In a
fan-in it silently named a different upstream depending on edge order. Reference an
upstream node by its alias.

Pipeline node configs declare cross-node data references via handlebars
templates like ``{{nodes.manual_trigger.output.asset_id}}``. These are
resolved at runtime (not at ASL generation or deploy time) because node
outputs live in S3 under the execution prefix — not in SFN state, which
only carries ``payload_uri``/``output_uri`` per the S3 URI protocol.

Resolution algorithm:
1. Walk all string values in ``config`` looking for ``{{nodes.<alias>.*}}``
   patterns.
2. For each unique alias referenced, fetch that node's ``output.json`` from
   the execution prefix (``<exec_prefix>/nodes/<instance_id>/output.json``).
3. Resolve the dotted path (``output.field.nested``) against the fetched
   output's ``data`` dict.
4. Substitute the resolved value into the config string. Full-string
   matches replace with the raw value (preserving type); partial matches
   within a larger string are stringified — strings verbatim, everything else
   as JSON, so ``true`` / ``{"a": 1}`` rather than Python's ``True`` /
   ``{'a': 1}``, and the same text the JS runtime produces.

A path may index a list: ``items[0].title``, ``items[-1]``, or the dotted
``items.0``. A reference may end in ``?? <default>`` (a JSON literal), used when the
value is missing; a defaulted reference is never an unresolved one.

5. Any reference that did not resolve — an unknown alias, an upstream with no
   output, a path that is absent or null — fails with
   :class:`UnresolvedReferenceError` listing every miss. Leaving the template in
   place handed the handler a literal ``"{{nodes...}}"`` string, which it then
   used as a value: an S3 key segment, an asset id sent to a service.

Only a MISSING ``output.json`` of a TRIGGER instance (``trigger_instances``)
falls back to the seeded trigger payload; any other node with no output reads
as unresolved, so it cannot silently pick up trigger data. Any
other read failure (AccessDenied, throttling) is raised so the middleware
classifies it, instead of reading as "this reference has no value".

The ``aliases`` map (alias → instance_id) must be baked into the SFN
context block by the ASL generator so the middleware can resolve aliases.
"""

from __future__ import annotations

import json
import re
from typing import Any

#: ``ClientError`` codes meaning "no such object". Mirrors
#: ``medialake_node_core.s3_helpers.is_missing_object``, inlined because this module
#: is also loaded standalone by file path (backend guardrail tests), with no package.
_MISSING_OBJECT_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


def is_missing_object(exc: BaseException) -> bool:
    """True only when ``exc`` says the object does not exist (see ``s3_helpers``)."""
    if isinstance(exc, FileNotFoundError | KeyError):
        return True
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict) and str(error.get("Code") or "") in _MISSING_OBJECT_CODES:
            return True
    return False


#: ``{{nodes.<alias>.output.<path>}}`` with an optional ``?? <default>``. A path is
#: dotted segments with ``[n]`` list indexes (``items[0].title``, ``items[-1]``); a
#: default is a JSON literal: a double-quoted string without quotes or backslashes,
#: a number, ``true``, ``false`` or ``null``. Groups: alias, path, default.
# One line on purpose: runtime_parity.test.mjs reads this line and compares it with
# the JS NODES_PATTERN, so the formatter must not split it.
_NODES_PATTERN = re.compile(r"\{\{nodes\.([a-zA-Z0-9_]+)\.output\.([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+|\[-?[0-9]+\])*)(?:\s*\?\?\s*(\"[^\"\\\\]*\"|-?[0-9]+(?:\.[0-9]+)?|true|false|null))?\}\}")  # fmt: skip

_PATH_STEP = re.compile(r"\[(-?[0-9]+)\]|([a-zA-Z0-9_]+)")

#: Marks "no ``??`` default given" (``None`` is a valid default: ``?? null``).
_NO_DEFAULT = object()


class PrevReferenceError(ValueError):
    """A config still references ``{{prev.*}}``, which is no longer resolvable."""


class UnresolvedReferenceError(ValueError):
    """One or more ``{{nodes.*}}`` references did not resolve.

    ``references`` lists every one, each as ``(reference, reason)``, so the author
    fixes them in one pass rather than one failed run at a time.
    """

    def __init__(self, references: list[tuple[str, str]]) -> None:
        self.references = references
        listed = "; ".join(f"{ref} ({reason})" for ref, reason in references)
        super().__init__(
            f"{len(references)} config reference(s) did not resolve: {listed}. A node "
            "cannot run on a reference it could not resolve; the literal template "
            "would otherwise reach the handler."
        )


#: Retained only to REFUSE it: a config still carrying {{prev.*}} must fail loudly
#: rather than have the reference silently survive into a handler as a literal.
_PREV_PATTERN = re.compile(r"\{\{prev\.[a-zA-Z0-9_.]+\}\}")


def resolve_reference_path(data: Any, path: str) -> Any:
    """Walk a reference path (``a.b[0].c``; a numeric segment also indexes a list).

    Returns ``None`` for anything missing: an absent key, an index out of range,
    or a step into a scalar.
    """
    current: Any = data
    for index, key in _PATH_STEP.findall(path):
        step = index if index else key
        if isinstance(current, dict) and not index:
            current = current.get(step)
        elif isinstance(current, list) and (index or step.lstrip("-").isdigit()):
            i = int(step)
            if not -len(current) <= i < len(current):
                return None
            current = current[i]
        else:
            return None
        if current is None:
            return None
    return current


def parse_default(literal: str | None) -> Any:
    """The value of a ``?? <default>`` literal, or :data:`_NO_DEFAULT` when absent."""
    if literal is None:
        return _NO_DEFAULT
    return json.loads(literal)


def embed_default(value: Any) -> str:
    """A default as text inside a larger string: strings verbatim, ``null`` empty."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value)


_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _snake(name: str) -> str:
    return _CAMEL_BOUNDARY.sub("_", name).lower()


def with_trigger_spelling_aliases(payload: dict[str, Any]) -> dict[str, Any]:
    """Public entry point for the trigger-envelope spelling tolerance.

    Exported because the same envelope reaches a SECOND template surface this
    module does not own: a node whose config carries its own ``{{field}}``
    template and renders it against its input inside the handler
    (``external-sfn-step``'s ``input_template``). That renderer had the identical
    miss — ``{{asset_id}}`` against an envelope that spells it ``assetId`` — and
    the literal ``"{{asset_id}}"`` became a path segment in the staged object key
    and the external machine's output prefix, so every re-run of an asset wrote
    over the previous run's results.

    One implementation rather than two: a node that re-derived this tolerance
    would drift from the resolver's, and the two disagreeing about what
    ``asset_id`` means is worse than either being wrong on its own.
    """
    return _with_spelling_aliases(payload)


def _with_spelling_aliases(payload: dict[str, Any]) -> dict[str, Any]:
    """Expose snake_case aliases for the trigger payload's camelCase keys.

    The trigger payload is the one place a camelCase envelope meets snake_case
    template references. It is now ``trigger-output/3``::

        {"schema": "trigger-output/3", "subject": {"kind": "asset", "assetId": "..."},
         "subjects": [...], "params": {}, "origin": {...}, "assetId": "..."}

    Every shipped template — 107 references across 28 template versions — asks for
    ``{{nodes.<trigger>.output.asset_id}}``, the spelling the payload used before
    the envelope was standardized. The key lookup missed, the reference resolved to
    nothing, and the LITERAL ``"{{nodes.manual_trigger.output.asset_id}}"`` travelled
    into handlers: one sent it as a path segment to the Asset Service and got a
    baffling ``403 Access denied``, and ``frame-extract-plan`` wrote a run's frames to
    ``.../frames/{{nodes.manual_trigger.output.asset_id}}/frame_000001.jpg`` while
    every step reported success.

    Both spellings are accepted here rather than in ``_resolve_path`` (which stays
    dumb, so a genuine typo against a NODE output still reads as unresolved) and
    rather than by rewriting the templates (which would leave every user-authored
    pipeline using the documented-at-the-time spelling broken). The function two
    lines below already tested for both spellings when deciding whether the payload
    was flat — only the path lookup was left behind.

    ``subject.assetId`` is also lifted to a top-level ``asset_id``/``assetId`` so a
    single-subject run resolves even if the flat key is ever dropped.
    """
    merged = dict(payload)
    for key, value in payload.items():
        normalized = _normalize(value)
        merged[key] = normalized
        alias = _snake(key)
        if alias != key:
            merged.setdefault(alias, normalized)
    subject = payload.get("subject")
    if isinstance(subject, dict):
        subject_asset = subject.get("assetId") or subject.get("asset_id")
        if subject_asset:
            merged.setdefault("asset_id", subject_asset)
            merged.setdefault("assetId", subject_asset)
    return merged


def _normalize(value: Any) -> Any:
    """Recursively add snake_case aliases inside the payload.

    Nested as well as top-level, so ``{{...output.origin.triggered_by}}`` resolves
    against ``origin.triggeredBy``. A reference names a path, and stopping the
    tolerance at depth 1 would make it work or not depending on how deep the author
    reached.
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            normalized = _normalize(item)
            out[key] = normalized
            alias = _snake(key)
            if alias != key:
                out.setdefault(alias, normalized)
        return out
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def _embed(value: Any) -> str:
    """Text for a value substituted INSIDE a larger string: strings verbatim, else JSON."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(value)


def resolve_node_variables(
    config: dict[str, Any],
    *,
    aliases: dict[str, str],
    execution_prefix: str,
    s3_helpers: Any,
    logger: Any = None,
    trigger_instances: Any = (),
) -> dict[str, Any]:
    """Resolve ``{{nodes.*}}`` templates in a node config.

    Args:
        config: The raw node configuration dict (may contain handlebars).
        aliases: Mapping of node alias → instance_id (from SFN context).
        execution_prefix: The execution's S3 prefix (e.g.
            ``executions/default/pipeline-id/exec-id/``).
        s3_helpers: A ``S3Helpers`` instance with ``get_json(uri)`` method.
        logger: Optional logger for debug/warning messages.
        trigger_instances: Instance ids of the pipeline's trigger nodes (from SFN
            context). Only these fall back to the seeded trigger payload.

    Returns:
        A new config dict with every reference resolved.

    Raises:
        UnresolvedReferenceError: Any ``{{nodes.*}}`` reference did not resolve
            (unknown alias, no output, or a path that is absent or null). Every
            miss is listed.
        PrevReferenceError: The config references ``{{prev.*}}``.
        Exception: Reading an upstream ``output.json`` failed for any reason
            other than the object not existing.
    """
    output_cache: dict[str, dict[str, Any] | None] = {}
    triggers = frozenset(trigger_instances or ())

    def _trigger_payload_uri() -> str:
        """Build the ``s3://`` URI of the seeded trigger payload.

        Reuses the node_output_uri path format and swaps the suffix so we
        never hand-build an S3 key (get_json requires a full ``s3://`` URI).
        """
        # node_output_uri → ``s3://{bucket}/{prefix}nodes/{id}/output.json``
        sample = s3_helpers.node_output_uri("_")
        root = sample.split("nodes/_/output.json")[0]
        return f"{root}trigger/payload.json"

    def _load_trigger_payload() -> dict[str, Any] | None:
        """The trigger node produces no ``output.json`` — its 'output' is the
        trigger event payload the trigger worker seeds at
        ``{prefix}/trigger/payload.json``. Referenced as
        ``{{nodes.<trigger_alias>.output.*}}``; the payload's ``detail``
        envelope is flattened so ``output.asset_id`` resolves against
        ``detail.asset_id`` (the EventBridge/manual shape).
        """
        try:
            raw = s3_helpers.get_json(_trigger_payload_uri())
        except Exception as exc:
            if not is_missing_object(exc):
                raise
            return None
        if not isinstance(raw, dict):
            return None
        # The trigger worker now writes a CANONICAL flat output (asset_id,
        # asset, uri, + user detail fields) — reference it directly. Legacy
        # payloads may still carry a ``detail`` envelope; flatten it as a
        # fallback so both shapes resolve.
        if "asset_id" in raw or "assetId" in raw or "uri" in raw:
            return _with_spelling_aliases(raw)
        detail = raw.get("detail")
        if isinstance(detail, dict):
            merged = dict(detail)
            merged.setdefault("detail", detail)
            return _with_spelling_aliases(merged)
        return _with_spelling_aliases(raw)

    def _fetch_output(instance_id: str) -> dict[str, Any] | None:
        if instance_id in output_cache:
            return output_cache[instance_id]
        # node_output_uri builds the correct ``s3://{bucket}/{prefix}nodes/
        # {id}/output.json`` URI (get_json requires a full s3:// URI — a bare
        # key silently fails and every reference reads as unresolved).
        uri = s3_helpers.node_output_uri(instance_id)
        data: dict[str, Any] | None
        try:
            raw = s3_helpers.get_json(uri)
            data = raw.get("data", raw) if isinstance(raw, dict) else {}
        except Exception as exc:
            if not is_missing_object(exc):
                raise
            # No output.json. Only a trigger (one the worker did not seed an
            # output.json for) stands in its payload; any other node did not run.
            data = _load_trigger_payload() if instance_id in triggers else None
            if data is None and logger:
                logger.debug("Could not fetch output for %s: %s", instance_id, exc)
        # The trigger worker DOES seed ``nodes/<trigger_instance>/output.json``
        # today, so the normal path above usually wins and the fallback never
        # runs. Its payload is the ``trigger-output/3`` envelope, which is
        # camelCase, while every template reference is snake_case — so the
        # spelling shim has to be applied HERE, keyed off the envelope's own
        # ``schema``, not only in the fallback. Keying on ``schema`` keeps the
        # tolerance exact: a misspelled field on an ordinary node's output is
        # still left unresolved rather than quietly matching something.
        if isinstance(data, dict) and str(data.get("schema") or "").startswith("trigger-output/"):
            data = _with_spelling_aliases(data)
        output_cache[instance_id] = data
        return data

    def _resolve_path(data: dict[str, Any], path: str) -> Any:
        return resolve_reference_path(data, path)

    unresolved: list[tuple[str, str]] = []

    def _lookup(alias: str, path: str) -> tuple[Any, str | None]:
        """``(value, None)`` when the reference resolves, else ``(None, reason)``."""
        instance_id = aliases.get(alias)
        if not instance_id:
            return None, f"no node has alias {alias!r}"
        output_data = _fetch_output(instance_id)
        if output_data is None:
            return None, f"node {alias!r} ({instance_id}) has no output"
        result = _resolve_path(output_data, path)
        if result is None:
            return None, f"node {alias!r} output has no value at {path!r}"
        return result, None

    def _miss(reference: str, reason: str) -> None:
        unresolved.append((reference, reason))
        if logger:
            logger.error("Unresolved node variable: %s (%s)", reference, reason)

    def _substitute_value(value: Any) -> Any:
        if not isinstance(value, str):
            if isinstance(value, dict):
                if isinstance(value.get("inline"), dict):
                    # An inline prompt: its body is Handlebars the
                    # Prompt Service renders, and a ``{{nodes.*}}`` lookalike in it is
                    # the author's text, not a reference. Upstream values reach the
                    # prompt only through its ``variables``.
                    return {
                        k: (v if k == "inline" else _substitute_value(v))
                        for k, v in value.items()
                    }
                return {k: _substitute_value(v) for k, v in value.items()}
            if isinstance(value, list):
                return [_substitute_value(item) for item in value]
            return value

        if _PREV_PATTERN.search(value):
            raise PrevReferenceError(
                f"{{{{prev.*}}}} is no longer supported ({value!r}). It meant "
                '"whichever inbound edge the compiler ordered first", so in a fan-in it '
                "named a different upstream depending on edge order. Reference the "
                "upstream node by its alias: {{nodes.<alias>.output.<path>}}."
            )

        # The ENTIRE string is one reference: substitute the value itself (type kept).
        # A ``?? <default>`` stands in for a missing value, so it is not a miss.
        full_match = _NODES_PATTERN.fullmatch(value)
        if full_match:
            result, reason = _lookup(full_match.group(1), full_match.group(2))
            if reason is not None:
                default = parse_default(full_match.group(3))
                if default is not _NO_DEFAULT:
                    return default
                _miss(value, reason)
                return value
            return result

        # EMBEDDED references: stringified into the surrounding text.
        def _replace(match: re.Match[str]) -> str:
            result, reason = _lookup(match.group(1), match.group(2))
            if reason is not None:
                default = parse_default(match.group(3))
                if default is not _NO_DEFAULT:
                    return embed_default(default)
                _miss(match.group(0), reason)
                return match.group(0)
            return _embed(result)

        return _NODES_PATTERN.sub(_replace, value)

    resolved_config = _substitute_value(config)
    if unresolved:
        raise UnresolvedReferenceError(unresolved)
    return resolved_config

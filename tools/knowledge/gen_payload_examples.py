#!/usr/bin/env python3
"""Generate schema-valid event examples for OKF contracts and producer domains.

Every example is synthesized solely from enforceable JSON Schema keywords. Local
``$ref`` values (including ``common.defs.schema.json``) are resolved; required
fields are emitted, optional conditional fields are omitted, and values honor
``const``, ``enum``, ``type``, ``format`` and common ``pattern`` constraints.

After generation, every example is validated against its source Draft 2020-12
schema using a local resolver store. Generation fails if any example is invalid.
"""

import json
import re
import sys
from pathlib import Path

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parent))
from domain_pages import page_for  # noqa: E402

OKF = Path("openwiki")
SCHEMAS = Path("contracts/events")
BEGIN = "<!-- generated:examples:begin -->"
END = "<!-- generated:examples:end -->"
UUID = "5b1e2a4c-9d0f-4e6a-8b3c-7d2f1e0a9c8b"

PLACEHOLDERS = {
    "tenant_id": "t-0a1b2c3d",
    "event_id": UUID,
    "correlation_id": "c9d8e7f6-a5b4-4c3d-9e2f-1a0b9c8d7e6f",
    "performed_by": "user-789",
    "asset_id": "asset-01HZX4Y2K3",
    "user_id": "user-789",
}


def pointer(document, fragment):
    value = document
    if fragment:
        for token in fragment.lstrip("/").split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            value = value[token]
    return value


def resolve(spec, root, file, documents):
    """Resolve a $ref and merge sibling constraints (Draft 2020-12 semantics)."""
    if "$ref" not in spec:
        return dict(spec), root, file
    ref = spec["$ref"]
    target, _, fragment = ref.partition("#")
    if target:
        ref_file = (file.parent / target).resolve()
        ref_root = documents[ref_file]
    else:
        ref_file, ref_root = file, root
    resolved = dict(pointer(ref_root, fragment))
    resolved.update({k: v for k, v in spec.items() if k != "$ref"})
    return resolved, ref_root, ref_file


def normalized(spec, root, file, documents):
    spec, root, file = resolve(spec, root, file, documents)
    # Choose the first oneOf/anyOf branch and merge its requirements. This
    # produces one deterministic valid shape (e.g. created_by_run_id rather
    # than created_by; pipelineVersion rather than draftId).
    for combinator in ("oneOf", "anyOf"):
        if spec.get(combinator):
            branch, branch_root, branch_file = normalized(
                spec[combinator][0], root, file, documents
            )
            if branch.get("properties"):
                spec.setdefault("properties", {}).update(branch["properties"])
            if branch.get("required"):
                spec["required"] = list(
                    dict.fromkeys(spec.get("required", []) + branch["required"])
                )
            root, file = branch_root, branch_file
            break
    # Satisfy a direct top-level if/then in the same deterministic way.
    if "if" in spec:
        condition = spec["if"]
        for name in condition.get("required", condition.get("properties", {}).keys()):
            if name in condition.get("properties", {}):
                base = dict(spec.setdefault("properties", {}).get(name, {}))
                base.update(condition["properties"][name])
                spec["properties"][name] = base
                spec["required"] = list(dict.fromkeys(spec.get("required", []) + [name]))
        consequence = spec.get("then", {})
        if isinstance(consequence, dict):
            if consequence.get("properties"):
                spec.setdefault("properties", {}).update(consequence["properties"])
            if consequence.get("required"):
                spec["required"] = list(
                    dict.fromkeys(spec.get("required", []) + consequence["required"])
                )
    # Merge allOf members. For if/then, make the first valid example satisfy
    # the `if` by emitting its required const discriminator, then merge `then`.
    for member in spec.get("allOf", []):
        selected = member
        if "if" in member:
            condition = member["if"]
            for name in condition.get("required", []):
                if name in condition.get("properties", {}):
                    base = dict(spec.setdefault("properties", {}).get(name, {}))
                    base.update(condition["properties"][name])
                    spec["properties"][name] = base
                    spec["required"] = list(
                        dict.fromkeys(spec.get("required", []) + [name])
                    )
            selected = member.get("then", {})
            if selected is True:
                selected = {}
        if selected is False:
            continue
        sub, sub_root, sub_file = normalized(selected, root, file, documents)
        if sub.get("properties"):
            spec.setdefault("properties", {}).update(sub["properties"])
        if sub.get("required"):
            spec["required"] = list(dict.fromkeys(spec.get("required", []) + sub["required"]))
        for key in ("type", "enum", "const", "format", "pattern", "items"):
            if key in sub and key not in spec:
                spec[key] = sub[key]
        root, file = sub_root, sub_file
    if not spec.get("properties") and not spec.get("type"):
        for combinator in ("oneOf", "anyOf"):
            if spec.get(combinator):
                return normalized(spec[combinator][0], root, file, documents)
    return spec, root, file


def string_value(name, spec):
    pattern = spec.get("pattern", "")
    if spec.get("format") == "date-time":
        return "2026-09-06T12:00:00Z"
    if spec.get("format") == "uuid" or "[0-9a-f]{8}" in pattern:
        return UUID
    if "sha256:[0-9a-f]{64}" in pattern:
        return "sha256:" + "0" * 64
    if "[a-f0-9]{64}" in pattern or "[A-Fa-f0-9]{64}" in pattern:
        return "0" * 64
    if ":(0|[1-9][0-9]{0,8})" in pattern:
        return "0:0"
    if name in PLACEHOLDERS:
        return PLACEHOLDERS[name]
    if name.endswith("_id"):
        return f"{name[:-3]}-123"
    if name.endswith(("_at", "_ts", "timestamp")):
        return "2026-09-06T12:00:00Z"
    minimum = max(1, int(spec.get("minLength", 1)))
    value = f"<{name}>"
    return value if len(value) >= minimum else "x" * minimum


def value_for(name, raw_spec, root, file, documents, depth):
    spec, root, file = normalized(raw_spec, root, file, documents)
    if "const" in spec:
        return spec["const"]
    if "enum" in spec:
        return spec["enum"][0]
    # A schema's own example wins over a synthesized placeholder: some patterns (a store
    # token, a nanosecond count) admit no angle-bracket placeholder.
    if spec.get("examples"):
        return spec["examples"][0]
    if "default" in spec:
        return spec["default"]
    type_name = spec.get("type")
    if isinstance(type_name, list):
        type_name = next((item for item in type_name if item != "null"), type_name[0])
    if type_name == "object" or "properties" in spec:
        return instance(spec, root, file, documents, depth + 1)
    if type_name == "array":
        count = max(1, int(spec.get("minItems", 1)))
        return [value_for(name, spec.get("items", {"type": "string"}), root, file, documents, depth + 1)
                for _ in range(count)]
    if type_name == "integer":
        return max(int(spec.get("minimum", 0)), 1)
    if type_name == "number":
        return max(float(spec.get("minimum", 0)), 1.0)
    if type_name == "boolean":
        return True
    return string_value(name, spec)


def instance(raw_schema, root, file, documents, depth=0):
    if depth > 8:
        return {}
    schema, root, file = normalized(raw_schema, root, file, documents)
    properties = schema.get("properties", {})
    required = [name for name in schema.get("required", []) if name in properties]
    return {
        name: value_for(name, properties[name], root, file, documents, depth)
        for name in required
    }


def replace_block(text, begin, end, block):
    if begin in text:
        return re.sub(
            re.escape(begin) + r".*?" + re.escape(end),
            lambda _match: block,
            text,
            flags=re.S,
        )
    return text.rstrip() + "\n\n" + block + "\n"


def main():
    documents = {file.resolve(): json.load(open(file)) for file in SCHEMAS.glob("*.schema.json")}
    by_id = {schema["$id"]: schema for schema in documents.values() if schema.get("$id")}
    detail_examples = {}
    generated = []

    for doc in sorted((OKF / "contracts").glob("*.md")):
        if doc.name == "index.md":
            continue
        schema_file = (SCHEMAS / f"{doc.stem}.schema.json").resolve()
        if schema_file not in documents:
            continue
        schema = documents[schema_file]
        envelope = instance(schema, schema, schema_file, documents)
        detail_type = envelope.get("detail-type", doc.stem)
        detail_examples[doc.stem] = (
            detail_type, envelope.get("source", ""), envelope.get("detail", {})
        )
        block = (
            f"{BEGIN}\n## Examples\n\n"
            f"Schema-valid minimal EventBridge envelope synthesized from "
            f"`contracts/events/{schema_file.name}`. Values honor `const`, `enum`, "
            f"`type`, `format`, `pattern`, and required-field constraints; angle-bracket "
            f"values are placeholders where the schema constrains only a string.\n\n"
            f"```json\n{json.dumps(envelope, indent=2)}\n```\n{END}"
        )
        doc.write_text(replace_block(doc.read_text(), BEGIN, END, block))
        generated.append((doc, schema_file, schema, envelope))

    # Inject the same validated detail into producer domain concepts.
    injected = 0
    for doc in sorted((OKF / "contracts").glob("*.md")):
        if doc.name == "index.md" or doc.stem not in detail_examples:
            continue
        producer = re.search(
            r"produced by \[[^\]]+\]\((?:\.\./|/)domains/([a-z_]+)/(?:concept|overview)\.md\)", doc.read_text()
        )
        if not producer:
            continue
        service = page_for(OKF / "domains" / producer.group(1), "event-example")
        if service is None:
            continue
        detail_type, source, detail = detail_examples[doc.stem]
        begin = f"<!-- generated:event-example:{doc.stem}:begin -->"
        end = f"<!-- generated:event-example:{doc.stem}:end -->"
        block = (
            f"{begin}\n### Emitted event example: `{detail_type}`\n\n"
            # The contract is NAMED, not linked. OpenWiki leaves openwiki/contracts/ out of its
            # page set (.openwikiignore), so it reports any Markdown link there as broken and,
            # at the end of every run, writes an inline "broken internal link" comment into
            # this generated block. The next regeneration removed it, the page hash moved, and
            # the page's grounded claims could never verify. A code-span path is checked by
            # check_prose_refs instead and is rewritten by neither tool.
            f"Schema-valid `detail` from the event contract (`openwiki/contracts/{doc.stem}.md`); "
            f"published with `source: {source}`:\n\n"
            f"```json\n{json.dumps(detail, indent=2)}\n```\n{end}"
        )
        text = service.read_text()
        if begin in text:
            text = replace_block(text, begin, end, block)
        else:
            if "\n## Examples" not in text:
                text = text.rstrip() + "\n\n## Examples\n"
            text = text.rstrip() + "\n\n" + block + "\n"
        service.write_text(text)
        injected += 1

    # Fail generation unless every committed example validates locally.
    errors = []
    for doc, schema_file, schema, envelope in generated:
        resolver = jsonschema.RefResolver.from_schema(schema, store=by_id)
        try:
            jsonschema.Draft202012Validator(schema, resolver=resolver).validate(envelope)
        except Exception as error:
            errors.append(f"{doc}: {str(error).splitlines()[0]}")
    if errors:
        raise SystemExit("invalid generated examples:\n" + "\n".join(errors))
    print(f"valid contract examples: {len(generated)}; producer domains injected: {injected}")


if __name__ == "__main__":
    main()

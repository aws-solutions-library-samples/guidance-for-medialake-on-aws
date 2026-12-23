#!/usr/bin/env python3
"""Deep, code-true per-domain evidence. No docstrings/prose are trusted.

Captures:
- routes: (VERB, path) parsed from @app.<verb>("...") decorators in api/routes and api.
- published_events: event class names actually CONSTRUCTED inside publish_event/publish_events/
  _publish_event(...) calls (real emission evidence, stronger than a class definition).
- event_classes_defined: classes in domain/events.py (for gap comparison).
- workers: worker dirs containing handler.py.
- domain_modules / infra_modules: python module inventory.
- cdk_detail_type_patterns: EventBridge detail_type literals/symbols in the domain's stack.
- stack_tables: table_name= values found in the domain's stack file (stack-declared, best-effort).
- shared_utilities_imports: parsed import roots.

Output: /tmp/domain_evidence.json
"""
from __future__ import annotations

import ast
import json
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src"
DOMAINS = ["assets","audit","nodes","indexes","connectors","pipelines","permissions","teams",
"users","tenants","integrations","config","me","agents","entities","prompts","templates","schema",
"media","search","dashboard","reviews","collections","platform_ops","models"]
STACK = {
"assets":"asset_service_stack.py","audit":"audit_service_stack.py","collections":"collections_service_stack.py",
"config":"config_service_stack.py","connectors":"connector_service_stack.py","entities":"entity_service_stack.py",
"pipelines":"pipelines_service_stack.py","reviews":"review_service_stack.py","search":"search_service_stack.py",
"templates":"templates_service_stack.py","users":"users_service_stack.py","agents":"agents_service_stack.py",
"dashboard":"dashboard_service_stack.py","integrations":"integration_service_stack.py","models":"models_service_stack.py",
"nodes":"nodes_service_stack.py","permissions":"permissions_service_stack.py","prompts":"prompts_service_stack.py",
"schema":"schema_service_stack.py","tenants":"tenants_service_stack.py","indexes":"index_service_stack.py",
"platform_ops":"platform_console_service_stack.py","notifications":"notifications_stack.py","uploads":"uploads_service_stack.py"}
PUBLISH = {"publish_event","publish_events","_publish_event","_publish_events"}
VERBS = {"get","post","put","patch","delete"}

def parse(p):
    try: return ast.parse(p.read_text(encoding="utf-8"))
    except Exception: return None

def routes_in(base):
    out=[]
    for sub in ("api/routes","api","views_api/routes"):
        d=base/sub
        if not d.exists(): continue
        for p in d.rglob("*.py"):
            t=parse(p)
            if not t: continue
            for node in ast.walk(t):
                if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)): continue
                for dec in node.decorator_list:
                    if (isinstance(dec,ast.Call) and isinstance(dec.func,ast.Attribute)
                            and dec.func.attr in VERBS and dec.args
                            and isinstance(dec.args[0],ast.Constant) and isinstance(dec.args[0].value,str)):
                        out.append((dec.func.attr.upper(), dec.args[0].value))
    # de-dupe, keep sorted for stable output
    return sorted(set(out))

def published_events(base):
    hits={}
    for p in base.rglob("*.py"):
        t=parse(p)
        if not t: continue
        for node in ast.walk(t):
            if not isinstance(node,ast.Call): continue
            f=node.func
            name=(f.id if isinstance(f,ast.Name) else f.attr if isinstance(f,ast.Attribute) else "")
            if name not in PUBLISH or not node.args: continue
            arg=node.args[0]
            if isinstance(arg,ast.Call) and isinstance(arg.func,ast.Name):
                hits.setdefault(arg.func.id,set()).add(str(p.relative_to(base)))
            elif isinstance(arg,ast.Name):
                hits.setdefault(f"(var:{arg.id})",set()).add(str(p.relative_to(base)))
    return {k:sorted(v) for k,v in hits.items()}

def defined_events(base):
    f=base/"domain/events.py"
    t=parse(f) if f.exists() else None
    return [n.name for n in (t.body if t else []) if isinstance(n,ast.ClassDef)]

def modules(base, sub):
    d=base/sub
    return sorted(p.stem for p in d.glob("*.py") if p.name!="__init__.py") if d.exists() else []

def workers(base):
    d=base/"workers"
    return sorted(w.name for w in d.iterdir() if w.is_dir() and (w/"handler.py").exists()) if d.exists() else []

def shared_imports(base):
    out=set()
    for p in base.rglob("*.py"):
        t=parse(p)
        if not t: continue
        for n in ast.walk(t):
            if isinstance(n,ast.ImportFrom) and n.module and (n.module=="shared_utilities" or n.module.startswith("shared_utilities.")):
                out.add(n.module.removeprefix("shared_utilities").lstrip(".") or "(root)")
    return sorted(out)

def cdk_patterns_and_tables(d):
    sf=STACK.get(d)
    patterns=set(); tables=set()
    files=[]
    if sf and (REPO/"infra/stacks"/sf).exists(): files.append(REPO/"infra/stacks"/sf)
    for p in files:
        s=p.read_text(encoding="utf-8")
        for m in re.finditer(r"detail_type\s*=\s*\[(.*?)\]",s,re.S):
            for x in re.finditer(r'["\']([^"\']+)["\']',m.group(1)): patterns.add(x.group(1))
            for x in re.finditer(r"EventTypes\.([A-Z_]+)",m.group(1)): patterns.add("EventTypes."+x.group(1))
            for x in re.finditer(r"ConsumedEvents\.([A-Z_]+)",m.group(1)): patterns.add("ConsumedEvents."+x.group(1))
        for x in re.finditer(r'table_name=(f?"[^"]+"|[A-Za-z_][A-Za-z0-9_.]*)',s): tables.add(x.group(1))
    return sorted(p for p in patterns if p!="s"), sorted(tables)

def emission_mechanisms(base):
    """Detect which event-emission mechanisms the domain uses (multiline-safe blob scan)."""
    blob = "\n".join(p.read_text(errors="ignore") for p in base.rglob("*.py"))
    mech = []
    if re.search(r"publish_event(s)?\(\s*[A-Z][A-Za-z0-9_]*\(", blob): mech.append("direct_publish_event_class")
    if re.search(r"(_publisher|publisher)\.publish\(", blob): mech.append("injected_publisher")
    if re.search(r"_publish_event\(", blob): mech.append("private_publish_helper")
    if re.search(r"event_publisher\.publish\(", blob): mech.append("custom_event_publisher")
    if re.search(r"put_events\(", blob): mech.append("boto3_put_events")
    if re.search(r"make_metadata_event\(|make_dataclass\(", blob): mech.append("event_factory")
    return mech

out={}
for d in DOMAINS:
    base=SRC/d
    if not base.exists(): continue
    pats,tables=cdk_patterns_and_tables(d)
    pub=published_events(base)
    out[d]={
        "routes":routes_in(base),
        "published_event_classes":pub,
        "defined_event_classes":defined_events(base),
        "emission_mechanisms":emission_mechanisms(base),
        "workers":workers(base),
        "domain_modules":modules(base,"domain"),
        "infra_modules":modules(base,"infra"),
        "shared_utilities_imports":shared_imports(base),
        "cdk_detail_type_patterns":pats,
        "stack_tables":tables,
        "has_handler":(base/"api/handler.py").exists(),
    }
pathlib.Path("/tmp/domain_evidence.json").write_text(json.dumps(out,indent=2))
print(f"Wrote /tmp/domain_evidence.json for {len(out)} domains")
for d,x in out.items():
    print(f"{d}: routes={len(x['routes'])} defined={len(x['defined_event_classes'])} direct_emitted={len([k for k in x['published_event_classes'] if not k.startswith('(var')])} mech={x['emission_mechanisms']}")

//! Generation contributions carried on the node-IO envelope (`generation`).
//!
//! Parity with `medialake_node_core.provenance` (Python), `provenance.ts` (JS) and
//! `Lineage.java`. Each entry is a provenance-contract `generationContribution`:
//! the Models service's snapshot of what was called (prompt id/version/slug/name,
//! model id/coordinate/name), the node's role for it, and where in the run the
//! call happened (`hops`, `sourceStep`, `sourceNodeRunId`).
//!
//! What a node's output carries is decided by its manifest `lineage.outputPolicy`
//! ([`output_generation`]): `auto` (own calls, else inputs' one hop further),
//! `append` (own and inputs'), `pass_through` (inputs' only), `none`.

use std::collections::HashSet;

use serde_json::{json, Map, Value};

pub const MAX_ENVELOPE_GENERATION: usize = 16;
pub const ASSURANCE_ASSERTED: &str = "asserted";
pub const POLICY_ENV: &str = "NODE_LINEAGE_OUTPUT_POLICY";
const POLICIES: [&str; 4] = ["auto", "append", "pass_through", "none"];
const OPTIONAL_STRINGS: [&str; 5] = [
    "enforcementMode",
    "invokedAt",
    "sourceStep",
    "sourceNodeRunId",
    "promptAlias",
];

fn text<'a>(obj: Option<&'a Map<String, Value>>, key: &str) -> Option<&'a str> {
    obj?.get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
}

/// A `resourceSnapshot` with exactly the contract's keys, or None without an id.
fn snapshot(raw: Option<&Value>, kind: &str) -> Option<Map<String, Value>> {
    let obj = raw?.as_object()?;
    let id = text(Some(obj), "id")?;
    let mut out = Map::new();
    out.insert("kind".into(), json!(kind));
    out.insert("id".into(), json!(id));
    out.insert(
        "nameAtWrite".into(),
        json!(obj.get("nameAtWrite").and_then(Value::as_str).unwrap_or("")),
    );
    match obj.get("version") {
        Some(Value::Number(n)) if n.is_i64() => {
            out.insert("version".into(), json!(n.as_i64().unwrap()));
        }
        Some(Value::String(s)) if !s.trim().is_empty() => {
            let s = s.trim();
            match s.parse::<i64>() {
                Ok(n) => out.insert("version".into(), json!(n)),
                Err(_) => out.insert("version".into(), json!(s)),
            };
        }
        _ => {}
    }
    if let Some(c) = text(Some(obj), "coordinate") {
        out.insert("coordinate".into(), json!(c));
    }
    Some(out)
}

/// A contract-shaped contribution, or None when it names no call.
pub fn normalize_contribution(raw: &Value) -> Option<Map<String, Value>> {
    let obj = raw.as_object()?;
    let invocation_id =
        text(Some(obj), "invocationId").or_else(|| text(Some(obj), "invocation_id"))?;
    let model = snapshot(obj.get("model"), "model")?;
    let mut out = Map::new();
    out.insert(
        "role".into(),
        json!(text(Some(obj), "role").unwrap_or("generation")),
    );
    out.insert("invocationId".into(), json!(invocation_id));
    out.insert("model".into(), Value::Object(model));
    out.insert("assurance".into(), json!(ASSURANCE_ASSERTED));
    if let Some(prompt) = snapshot(obj.get("prompt"), "prompt") {
        out.insert("prompt".into(), Value::Object(prompt));
    }
    for key in OPTIONAL_STRINGS {
        if let Some(v) = text(Some(obj), key) {
            out.insert(key.into(), json!(v));
        }
    }
    if let Some(h) = obj.get("hops").and_then(Value::as_i64).filter(|h| *h >= 0) {
        out.insert("hops".into(), json!(h));
    }
    if let Some(att) = obj.get("attestation").and_then(Value::as_object) {
        if text(Some(att), "scheme").is_some() && text(Some(att), "signature").is_some() {
            out.insert("attestation".into(), Value::Object(att.clone()));
            let attested = text(Some(obj), "assurance") == Some("attested");
            out.insert(
                "assurance".into(),
                json!(if attested {
                    "attested"
                } else {
                    ASSURANCE_ASSERTED
                }),
            );
        }
    }
    Some(out)
}

/// A contribution from a Models service result: its `generation` snapshot, or (for a
/// result that predates it) `provider`/`diagnostics` identities only, empty names.
pub fn contribution_from_result(
    result: &Value,
    role: &str,
    prompt_id: Option<&str>,
    prompt_alias: Option<&str>,
) -> Option<Map<String, Value>> {
    let obj = result.as_object()?;
    if let Some(generation) = obj.get("generation").and_then(Value::as_object) {
        let mut raw = generation.clone();
        raw.insert("role".into(), json!(role));
        if let Some(mut c) = normalize_contribution(&Value::Object(raw)) {
            if let Some(alias) = prompt_alias.filter(|a| !a.is_empty()) {
                if c.contains_key("prompt") {
                    c.insert("promptAlias".into(), json!(alias));
                }
            }
            c.insert("hops".into(), json!(0));
            return Some(c);
        }
    }
    let provider = obj.get("provider").and_then(Value::as_object);
    let diagnostics = obj.get("diagnostics").and_then(Value::as_object);
    let invocation_id = text(diagnostics, "invocationId")?;
    let provider_id = text(provider, "id").or_else(|| text(provider, "providerId"));
    let model_id = text(provider, "modelId").or_else(|| text(provider, "providerModelId"))?;
    let coordinate = match provider_id {
        Some(p) => format!("{p}/{model_id}"),
        None => model_id.to_string(),
    };
    let mut raw = json!({
        "role": role,
        "invocationId": invocation_id,
        "model": {"id": model_id, "coordinate": coordinate},
        "hops": 0,
    });
    if let Some(e) = text(diagnostics, "enforcementMode") {
        raw["enforcementMode"] = json!(e);
    }
    if let Some(p) = prompt_id.filter(|p| !p.is_empty()) {
        let mut prompt = json!({"id": p});
        if let Some(v) = diagnostics.and_then(|d| d.get("promptVersion")) {
            prompt["version"] = v.clone();
        }
        raw["prompt"] = prompt;
    }
    let mut c = normalize_contribution(&raw)?;
    if let Some(alias) = prompt_alias.filter(|a| !a.is_empty()) {
        if c.contains_key("prompt") {
            c.insert("promptAlias".into(), json!(alias));
        }
    }
    Some(c)
}

/// The contributions carried on a node-IO envelope.
pub fn envelope_generation(envelope: &Map<String, Value>) -> (Vec<Value>, bool) {
    let records = envelope
        .get("generation")
        .and_then(Value::as_array)
        .map(|list| {
            list.iter()
                .filter_map(normalize_contribution)
                .map(Value::Object)
                .collect()
        })
        .unwrap_or_default();
    let truncated = envelope
        .get("generation_truncated")
        .and_then(Value::as_bool)
        == Some(true);
    (records, truncated)
}

/// `lineage.outputPolicy` for this node: env override, shipped manifest, else `auto`.
pub fn output_policy() -> String {
    if let Ok(v) = std::env::var(POLICY_ENV) {
        if POLICIES.contains(&v.trim()) {
            return v.trim().to_string();
        }
    }
    let roots = [
        std::env::var("NODE_MANIFEST_PATH").ok(),
        std::env::var("LAMBDA_TASK_ROOT").ok(),
        std::env::current_dir()
            .ok()
            .map(|p| p.display().to_string()),
    ];
    for root in roots.into_iter().flatten().filter(|r| !r.is_empty()) {
        let path = if root.ends_with("node-manifest.json") {
            std::path::PathBuf::from(root)
        } else {
            std::path::Path::new(&root).join("node-manifest.json")
        };
        if let Ok(text) = std::fs::read_to_string(&path) {
            if let Ok(manifest) = serde_json::from_str::<Value>(&text) {
                if let Some(p) = manifest["lineage"]["outputPolicy"].as_str() {
                    if POLICIES.contains(&p) {
                        return p.to_string();
                    }
                }
            }
            break;
        }
    }
    "auto".to_string()
}

fn push_unique(into: &mut Vec<Value>, seen: &mut HashSet<String>, c: Map<String, Value>) {
    let key = c["invocationId"].as_str().unwrap_or_default().to_string();
    if seen.insert(key) {
        into.push(Value::Object(c));
    }
}

/// The `generation` a node's output envelope carries, under `policy`.
pub fn output_generation(
    own: &[Value],
    inherited: &[Value],
    inherited_truncated: bool,
    step_name: &str,
    node_run_id: &str,
    policy: &str,
) -> (Vec<Value>, bool) {
    let policy = if POLICIES.contains(&policy) {
        policy
    } else {
        "auto"
    };
    if policy == "none" {
        return (vec![], false);
    }
    let mut mine: Vec<Value> = Vec::new();
    let mut seen_own = HashSet::new();
    for mut c in own.iter().filter_map(normalize_contribution) {
        c.insert("hops".into(), json!(0));
        if !step_name.is_empty() {
            c.insert("sourceStep".into(), json!(step_name));
        }
        if !node_run_id.is_empty() {
            c.insert("sourceNodeRunId".into(), json!(node_run_id));
        }
        push_unique(&mut mine, &mut seen_own, c);
    }
    let mut records: Vec<Value> = Vec::new();
    let mut truncated = false;
    let mut seen = HashSet::new();
    let use_inherited =
        policy == "pass_through" || policy == "append" || (policy == "auto" && mine.is_empty());
    if policy == "append" || (policy == "auto" && !mine.is_empty()) {
        for c in mine {
            push_unique(&mut records, &mut seen, c.as_object().unwrap().clone());
        }
    }
    if use_inherited {
        truncated = inherited_truncated;
        for mut c in inherited.iter().filter_map(normalize_contribution) {
            let hops = c.get("hops").and_then(Value::as_i64).unwrap_or(0);
            c.insert("hops".into(), json!(hops + 1));
            push_unique(&mut records, &mut seen, c);
        }
    }
    if records.len() > MAX_ENVELOPE_GENERATION {
        records.truncate(MAX_ENVELOPE_GENERATION);
        truncated = true;
    }
    (records, truncated)
}

pub fn stamp_envelope(envelope: &mut Value, generation: Vec<Value>, truncated: bool) {
    if let Some(obj) = envelope.as_object_mut() {
        if !generation.is_empty() {
            obj.insert("generation".into(), Value::Array(generation));
        }
        if truncated {
            obj.insert("generation_truncated".into(), Value::Bool(true));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn contribution(inv: &str, hops: i64) -> Value {
        json!({
            "role": "segmentation",
            "invocationId": inv,
            "hops": hops,
            "model": {"kind": "model", "id": "m", "coordinate": "prov/m", "nameAtWrite": "M"},
            "prompt": {"kind": "prompt", "id": "p", "version": 1, "nameAtWrite": "P"},
        })
    }

    #[test]
    fn normalize_keeps_the_contract_shape() {
        let mut raw = contribution("i", 2);
        raw["x_unknown"] = json!(1);
        raw.as_object_mut().unwrap().remove("role");
        let out = normalize_contribution(&raw).unwrap();
        assert_eq!(out["role"], "generation");
        assert_eq!(out["assurance"], "asserted");
        assert!(out.get("x_unknown").is_none());
        assert!(normalize_contribution(&json!({"role": "r"})).is_none());
    }

    #[test]
    fn auto_own_calls_are_hop_zero_and_replace_inherited() {
        let inherited = vec![contribution("old", 0)];
        let (records, truncated) = output_generation(
            &[contribution("mine", 5)],
            &inherited,
            false,
            "s",
            "nr",
            "auto",
        );
        assert_eq!(records.len(), 1);
        assert_eq!(records[0]["invocationId"], "mine");
        assert_eq!(records[0]["hops"], 0);
        assert_eq!(records[0]["sourceStep"], "s");
        assert_eq!(records[0]["sourceNodeRunId"], "nr");
        assert!(!truncated);
    }

    #[test]
    fn policies() {
        let own = [contribution("mine", 0)];
        let inherited = [contribution("old", 0)];
        let (append, _) = output_generation(&own, &inherited, false, "s", "nr", "append");
        assert_eq!(append.len(), 2);
        assert_eq!(append[1]["hops"], 1);
        let (pass, _) = output_generation(&own, &inherited, false, "s", "nr", "pass_through");
        assert_eq!(pass[0]["invocationId"], "old");
        let (none, _) = output_generation(&own, &inherited, false, "s", "nr", "none");
        assert!(none.is_empty());
    }

    #[test]
    fn inherited_records_move_one_hop_and_dedupe() {
        let rec = contribution("inv-1", 1);
        let (records, _) = output_generation(&[], &[rec.clone(), rec], false, "", "", "auto");
        assert_eq!(records.len(), 1);
        assert_eq!(records[0]["hops"], 2);
    }

    #[test]
    fn overflow_is_truncated_and_junk_is_dropped() {
        let many: Vec<Value> = (0..=MAX_ENVELOPE_GENERATION)
            .map(|i| contribution(&format!("i{i}"), 0))
            .chain(std::iter::once(json!({"hops": 1})))
            .collect();
        let (records, truncated) = output_generation(&[], &many, false, "", "", "auto");
        assert_eq!(records.len(), MAX_ENVELOPE_GENERATION);
        assert!(truncated);
    }

    #[test]
    fn from_result_reads_the_snapshot_and_falls_back_to_identities() {
        let result = json!({
            "generation": {
                "invocationId": "inv-1",
                "model": {"kind": "model", "id": "mdl", "coordinate": "twelvelabs/pegasus1.5", "nameAtWrite": "Pegasus 1.5"},
                "prompt": {"kind": "prompt", "id": "01M3", "version": 4, "nameAtWrite": "News Segment Metadata"},
            }
        });
        let c = contribution_from_result(&result, "segmentation", None, Some("latest")).unwrap();
        assert_eq!(c["prompt"]["nameAtWrite"], "News Segment Metadata");
        assert_eq!(c["promptAlias"], "latest");
        assert_eq!(c["hops"], 0);
        let legacy = json!({"provider": {"id": "bedrock", "modelId": "m"}, "diagnostics": {"invocationId": "x", "promptVersion": 2}});
        let c = contribution_from_result(&legacy, "r", Some("p"), None).unwrap();
        assert_eq!(c["model"]["coordinate"], "bedrock/m");
        assert_eq!(c["model"]["nameAtWrite"], "");
        assert_eq!(c["prompt"]["version"], 2);
        assert!(contribution_from_result(&json!({}), "r", None, None).is_none());
    }

    #[test]
    fn envelope_round_trip() {
        let mut env = json!({"data": {}});
        stamp_envelope(&mut env, vec![contribution("i", 0)], true);
        let (records, truncated) = envelope_generation(env.as_object().unwrap());
        assert_eq!(records.len(), 1);
        assert!(truncated);
        let mut empty = json!({"data": {}});
        stamp_envelope(&mut empty, vec![], false);
        assert!(empty.get("generation").is_none());
    }
}

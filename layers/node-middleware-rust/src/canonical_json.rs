//! Canonical JSON serialization + the replay digest identity set.
//!
//! A byte-exact Rust port of the Python (`medialake_node_core.canonical_json`)
//! and TypeScript (`node_middleware/canonical_json.ts`) serializers. All three
//! MUST reproduce every vector in `contracts/replay/canonical-json-vectors.json`
//! byte-for-byte — a divergence silently breaks every replay key.
//!
//! Rules (see `openwiki/concepts/pipeline-replay-playback.md`):
//! 1. Object keys sorted lexicographically at every depth by **UTF-16 code
//!    unit** (JS default string sort), not code point.
//! 2. Arrays preserve order.
//! 3. `null`-valued object keys are omitted; `null` inside arrays is preserved.
//! 4. Strings escaped exactly like `JSON.stringify` (short escapes for
//!    `\b \f \n \r \t`, lowercase `\u00xx` for other control chars, non-ASCII raw).
//! 5. Numbers via the ECMAScript `Number::toString(10)` algorithm.
//! 6. Minified output.

use serde_json::Value;
use sha2::{Digest, Sha256};

/// Serialize a `serde_json::Value` to canonical JSON per the rules.
pub fn canonical_json(value: &Value) -> String {
    let mut out = String::new();
    write_value(value, &mut out);
    out
}

/// `sha256:<hex>` over the canonical JSON encoding of `value`.
pub fn sha256_digest(value: &Value) -> String {
    let encoded = canonical_json(value);
    let mut hasher = Sha256::new();
    hasher.update(encoded.as_bytes());
    format!("sha256:{}", hex::encode(hasher.finalize()))
}

fn write_value(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&format_number(n)),
        Value::String(s) => write_string(s, out),
        Value::Array(arr) => {
            out.push('[');
            for (i, item) in arr.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                // null is preserved inside arrays (rule 3).
                write_value(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            // Collect keys, drop null-valued (rule 3), sort by UTF-16 code unit.
            let mut keys: Vec<&String> = map
                .iter()
                .filter(|(_, v)| !v.is_null())
                .map(|(k, _)| k)
                .collect();
            keys.sort_by(|a, b| utf16_units(a).cmp(&utf16_units(b)));
            out.push('{');
            for (i, key) in keys.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_string(key, out);
                out.push(':');
                write_value(&map[*key], out);
            }
            out.push('}');
        }
    }
}

/// UTF-16 code-unit sequence — the JS default string sort key.
fn utf16_units(s: &str) -> Vec<u16> {
    s.encode_utf16().collect()
}

/// Escape a string exactly like `JSON.stringify` (raw UTF-8, lowercase \u00xx).
fn write_string(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{0008}' => out.push_str("\\b"),
            '\u{000C}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// ECMAScript `Number::toString(10)` for a JSON number.
///
/// Integral values render without a decimal point/exponent below 1e21; the
/// exponential form applies at >= 1e21 and < 1e-6, matching JS `String(n)`.
fn format_number(n: &serde_json::Number) -> String {
    // Integers: emit verbatim (serde_json keeps the integer form under
    // arbitrary_precision, so this covers i64/u64 and integral big values).
    if n.is_i64() {
        return n.as_i64().unwrap().to_string();
    }
    if n.is_u64() {
        return n.as_u64().unwrap().to_string();
    }
    let f = n
        .as_f64()
        .expect("finite JSON number");
    format_f64(f)
}

/// The ECMAScript number-to-string algorithm for a finite f64.
fn format_f64(value: f64) -> String {
    if value == 0.0 {
        return "0".to_string(); // JS String(-0) === "0"
    }
    let negative = value < 0.0;
    let abs = value.abs();

    // Shortest round-trip representation. Rust's `{}` on f64 is shortest and
    // round-trips, matching Python repr / JS shortest digits.
    let s = format!("{}", abs);

    // Split into mantissa + base-10 exponent.
    let (mantissa, exp10) = match s.split_once(['e', 'E']) {
        Some((m, e)) => (m.to_string(), e.parse::<i64>().unwrap()),
        None => (s, 0i64),
    };
    let (int_part, frac_part) = match mantissa.split_once('.') {
        Some((i, f)) => (i.to_string(), f.to_string()),
        None => (mantissa, String::new()),
    };
    let combined = format!("{}{}", int_part, frac_part);
    let raw_digits = combined.trim_start_matches('0').to_string();
    let digits = raw_digits.trim_end_matches('0').to_string();
    let digits = if digits.is_empty() {
        "0".to_string()
    } else {
        digits
    };
    let leading_zeros = combined.len() as i64 - raw_digits.len() as i64;
    let n = int_part.len() as i64 - leading_zeros + exp10;
    let k = digits.len() as i64;

    let out = if k <= n && n <= 21 {
        // integer, pad with zeros
        let mut o = digits.clone();
        o.push_str(&"0".repeat((n - k) as usize));
        o
    } else if 0 < n && n <= 21 {
        format!("{}.{}", &digits[..n as usize], &digits[n as usize..])
    } else if -6 < n && n <= 0 {
        format!("0.{}{}", "0".repeat((-n) as usize), digits)
    } else if k == 1 {
        let e = n - 1;
        format!("{}e{}{}", digits, if e >= 0 { "+" } else { "-" }, e.abs())
    } else {
        let e = n - 1;
        format!(
            "{}.{}e{}{}",
            &digits[..1],
            &digits[1..],
            if e >= 0 { "+" } else { "-" },
            e.abs()
        )
    };

    if negative {
        format!("-{}", out)
    } else {
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn empty_object() {
        assert_eq!(canonical_json(&json!({})), "{}");
    }

    #[test]
    fn key_ordering_and_null_drop() {
        let v = json!({"b": {"z": 1, "a": {"m": 2, "c": 3}}, "a": 1, "Z": true});
        assert_eq!(
            canonical_json(&v),
            "{\"Z\":true,\"a\":1,\"b\":{\"a\":{\"c\":3,\"m\":2},\"z\":1}}"
        );
    }

    #[test]
    fn null_dropped_in_objects_kept_in_arrays() {
        let v = json!({"keep": [1, null, "x"], "drop": null, "nested": {"also_dropped": null, "v": 0}});
        assert_eq!(canonical_json(&v), "{\"keep\":[1,null,\"x\"],\"nested\":{\"v\":0}}");
    }
}

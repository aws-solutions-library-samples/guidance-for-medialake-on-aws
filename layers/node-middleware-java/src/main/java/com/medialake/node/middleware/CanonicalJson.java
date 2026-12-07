package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.Map;

/**
 * Canonical JSON serialization + sha256 digest — a byte-exact port of the
 * Python ({@code medialake_node_core.canonical_json}), TypeScript, and Rust
 * serializers. All four MUST reproduce every vector in
 * {@code contracts/replay/canonical-json-vectors.json} byte-for-byte; a
 * divergence silently breaks every replay key.
 *
 * <p>Rules:
 * <ol>
 *   <li>Object keys sorted by UTF-16 code unit at every depth. Java {@code String}
 *       is UTF-16 and {@link String#compareTo} compares by char (UTF-16 code
 *       unit), so it matches the JS default string sort directly.</li>
 *   <li>Arrays preserve order.</li>
 *   <li>{@code null}-valued object keys are omitted; {@code null} in arrays kept.</li>
 *   <li>Strings escaped like {@code JSON.stringify} (short escapes for
 *       {@code \b \f \n \r \t}, lowercase {@code \\u00xx} for other control
 *       chars, non-ASCII raw).</li>
 *   <li>Numbers via the ECMAScript {@code Number::toString(10)} algorithm.</li>
 *   <li>Minified output.</li>
 * </ol>
 */
public final class CanonicalJson {

    private CanonicalJson() {}

    /** Serialize a Jackson node to canonical JSON. */
    public static String canonicalize(JsonNode value) {
        StringBuilder sb = new StringBuilder();
        write(value, sb);
        return sb.toString();
    }

    /** {@code sha256:<hex>} over the canonical JSON encoding of {@code value}. */
    public static String sha256Digest(JsonNode value) {
        byte[] encoded = canonicalize(value).getBytes(StandardCharsets.UTF_8);
        try {
            byte[] hash = MessageDigest.getInstance("SHA-256").digest(encoded);
            StringBuilder hex = new StringBuilder(hash.length * 2);
            for (byte b : hash) {
                hex.append(Character.forDigit((b >> 4) & 0xF, 16));
                hex.append(Character.forDigit(b & 0xF, 16));
            }
            return "sha256:" + hex;
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 unavailable", e);
        }
    }

    private static void write(JsonNode value, StringBuilder sb) {
        if (value == null || value.isNull()) {
            sb.append("null");
        } else if (value.isBoolean()) {
            sb.append(value.booleanValue() ? "true" : "false");
        } else if (value.isNumber()) {
            sb.append(formatNumber(value));
        } else if (value.isTextual()) {
            writeString(value.textValue(), sb);
        } else if (value.isArray()) {
            sb.append('[');
            ArrayNode arr = (ArrayNode) value;
            for (int i = 0; i < arr.size(); i++) {
                if (i > 0) {
                    sb.append(',');
                }
                write(arr.get(i), sb); // null preserved inside arrays
            }
            sb.append(']');
        } else if (value.isObject()) {
            ObjectNode obj = (ObjectNode) value;
            // Collect non-null keys, sort by UTF-16 code unit (String natural order).
            List<String> keys = new ArrayList<>();
            Iterator<Map.Entry<String, JsonNode>> it = obj.fields();
            while (it.hasNext()) {
                Map.Entry<String, JsonNode> e = it.next();
                if (e.getValue() != null && !e.getValue().isNull()) {
                    keys.add(e.getKey());
                }
            }
            keys.sort(CanonicalJson::compareUtf16);
            sb.append('{');
            boolean first = true;
            for (String k : keys) {
                if (!first) {
                    sb.append(',');
                }
                first = false;
                writeString(k, sb);
                sb.append(':');
                write(obj.get(k), sb);
            }
            sb.append('}');
        } else {
            throw new IllegalArgumentException("Not canonical-JSON serializable: " + value.getNodeType());
        }
    }

    /** UTF-16 code-unit comparison — identical to JS default string sort. */
    static int compareUtf16(String a, String b) {
        int n = Math.min(a.length(), b.length());
        for (int i = 0; i < n; i++) {
            char ca = a.charAt(i);
            char cb = b.charAt(i);
            if (ca != cb) {
                return ca - cb;
            }
        }
        return a.length() - b.length();
    }

    private static void writeString(String s, StringBuilder sb) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c); // non-ASCII kept raw (UTF-8 on encode)
                    }
            }
        }
        sb.append('"');
    }

    /**
     * ECMAScript {@code Number::toString(10)} for a JSON number. Integral values
     * emit verbatim; doubles use {@link EcmaNumber#toEcmaString(double)}.
     */
    private static String formatNumber(JsonNode n) {
        if (n.isIntegralNumber() && !n.isBigInteger()) {
            return n.bigIntegerValue().toString();
        }
        if (n.isBigInteger()) {
            return n.bigIntegerValue().toString();
        }
        return EcmaNumber.toEcmaString(n.doubleValue());
    }
}

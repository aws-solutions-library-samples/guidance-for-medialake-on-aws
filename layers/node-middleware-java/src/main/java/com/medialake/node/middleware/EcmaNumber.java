package com.medialake.node.middleware;

import java.math.BigDecimal;

/**
 * The ECMAScript {@code Number::toString(10)} algorithm for a finite double,
 * so Java emits the same bytes as JS {@code String(n)} / Python / Rust:
 * {@code 1.5e16 -> "15000000000000000"}, {@code 1e-7 -> "1e-7"},
 * {@code 1e21 -> "1e+21"}, {@code 0.1 -> "0.1"}.
 *
 * <p>Java's {@link Double#toString} is NOT ECMAScript-compatible ({@code 1.0}
 * renders as {@code "1.0"}, exponents differ), so this reimplements the spec
 * over the shortest round-tripping decimal digits.
 */
final class EcmaNumber {

    private EcmaNumber() {}

    static String toEcmaString(double value) {
        if (value == 0.0) {
            return "0"; // JS String(-0) === "0"
        }
        if (Double.isNaN(value) || Double.isInfinite(value)) {
            throw new IllegalArgumentException("NaN/Infinity are not valid canonical JSON numbers");
        }
        boolean negative = value < 0;
        double abs = Math.abs(value);

        // Shortest round-tripping representation. Double.toString produces the
        // shortest decimal that round-trips; we then re-derive (digits, n) from
        // it, matching Python repr / JS shortest digits.
        String s = shortestRepr(abs);

        String mantissa;
        int exp10;
        int e = indexOfExp(s);
        if (e >= 0) {
            mantissa = s.substring(0, e);
            exp10 = Integer.parseInt(s.substring(e + 1));
        } else {
            mantissa = s;
            exp10 = 0;
        }
        String intPart;
        String fracPart;
        int dot = mantissa.indexOf('.');
        if (dot >= 0) {
            intPart = mantissa.substring(0, dot);
            fracPart = mantissa.substring(dot + 1);
        } else {
            intPart = mantissa;
            fracPart = "";
        }
        String combined = intPart + fracPart;
        String rawDigits = stripLeadingZeros(combined);
        String digits = stripTrailingZeros(rawDigits);
        if (digits.isEmpty()) {
            digits = "0";
        }
        int leadingZeros = combined.length() - rawDigits.length();
        int nVal = intPart.length() - leadingZeros + exp10;
        int k = digits.length();

        String out;
        if (k <= nVal && nVal <= 21) {
            out = digits + "0".repeat(nVal - k);
        } else if (0 < nVal && nVal <= 21) {
            out = digits.substring(0, nVal) + "." + digits.substring(nVal);
        } else if (-6 < nVal && nVal <= 0) {
            out = "0." + "0".repeat(-nVal) + digits;
        } else if (k == 1) {
            int exp = nVal - 1;
            out = digits + "e" + (exp >= 0 ? "+" : "-") + Math.abs(exp);
        } else {
            int exp = nVal - 1;
            out = digits.charAt(0) + "." + digits.substring(1) + "e" + (exp >= 0 ? "+" : "-") + Math.abs(exp);
        }
        return negative ? "-" + out : out;
    }

    /**
     * The shortest decimal string that round-trips to {@code abs}, in plain or
     * scientific form. Java's {@link Double#toString} is shortest-round-trip;
     * we normalise its exponent marker to lowercase {@code e} and strip the
     * Java-only trailing {@code .0} so the digit extraction above is uniform.
     */
    private static String shortestRepr(double abs) {
        // Double.toString gives shortest round-trip digits. Normalise form.
        String s = Double.toString(abs); // e.g. "1.0", "1.0E16", "1.0E-7", "0.1"
        s = s.replace('E', 'e');
        return s;
    }

    private static int indexOfExp(String s) {
        return s.indexOf('e');
    }

    private static String stripLeadingZeros(String s) {
        int i = 0;
        while (i < s.length() && s.charAt(i) == '0') {
            i++;
        }
        return s.substring(i);
    }

    private static String stripTrailingZeros(String s) {
        int i = s.length();
        while (i > 0 && s.charAt(i - 1) == '0') {
            i--;
        }
        return s.substring(0, i);
    }

    /** Unused fallback kept for reference: exact decimal via BigDecimal. */
    @SuppressWarnings("unused")
    private static String exact(double abs) {
        return new BigDecimal(abs).toPlainString();
    }
}

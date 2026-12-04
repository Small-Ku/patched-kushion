package de.kwoo.shion.extension.photos;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;

/** The patcher embeds the validated binding; no runtime guessing or fallback. */
final class NativeBindings {
    private static final Map<String, String> VALUES = decode(encodedContract());

    private NativeBindings() {}

    private static String encodedContract() {
        return "__KUSHION_PHOTOS_NATIVE_BINDINGS__";
    }

    private static Map<String, String> decode(String encoded) {
        Map<String, String> values = new HashMap<>();
        for (String row : encoded.split(";")) {
            String[] pair = row.split("=", -1);
            if (pair.length != 2 || pair[0].isEmpty() || pair[1].isEmpty()
                    || values.put(pair[0], pair[1]) != null) {
                throw new IllegalStateException("Invalid Photos native binding");
            }
        }
        return Collections.unmodifiableMap(values);
    }

    static String get(String role) {
        String value = VALUES.get(role);
        if (value == null) throw new IllegalStateException("Missing Photos binding: " + role);
        return value;
    }
}

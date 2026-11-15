package rote.jvm;

import java.io.IOException;
import java.io.Writer;
import java.util.Collection;
import java.util.Map;
import java.util.TreeMap;

/** Minimal deterministic JSON writer: maps are written with sorted keys. */
final class Json {
    private Json() {}

    static void write(Writer out, Object value) throws IOException {
        if (value == null) {
            out.write("null");
        } else if (value instanceof String s) {
            string(out, s);
        } else if (value instanceof Boolean || value instanceof Integer || value instanceof Long) {
            out.write(value.toString());
        } else if (value instanceof Map<?, ?> map) {
            out.write('{');
            boolean first = true;
            for (Map.Entry<?, ?> e : new TreeMap<>(map).entrySet()) {
                if (!first) out.write(',');
                first = false;
                string(out, e.getKey().toString());
                out.write(':');
                write(out, e.getValue());
            }
            out.write('}');
        } else if (value instanceof Collection<?> list) {
            out.write('[');
            boolean first = true;
            for (Object o : list) {
                if (!first) out.write(',');
                first = false;
                write(out, o);
            }
            out.write(']');
        } else if (value instanceof int[] ints) {
            out.write('[');
            for (int i = 0; i < ints.length; i++) {
                if (i > 0) out.write(',');
                out.write(Integer.toString(ints[i]));
            }
            out.write(']');
        } else {
            string(out, value.toString());
        }
    }

    private static void string(Writer out, String s) throws IOException {
        out.write('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> out.write("\\\"");
                case '\\' -> out.write("\\\\");
                case '\n' -> out.write("\\n");
                case '\r' -> out.write("\\r");
                case '\t' -> out.write("\\t");
                default -> {
                    if (c < 0x20) out.write(String.format("\\u%04x", (int) c));
                    else out.write(c);
                }
            }
        }
        out.write('"');
    }
}

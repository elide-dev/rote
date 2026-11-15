package dev.elide.truffledata.bebop;

import dev.elide.truffledata.Missing;
import dev.elide.truffledata.bebop.BebopException.Kind;
import dev.elide.truffledata.bebop.BebopSchema.Branch;
import dev.elide.truffledata.bebop.BebopSchema.Definition;
import dev.elide.truffledata.bebop.BebopSchema.EnumDef;
import dev.elide.truffledata.bebop.BebopSchema.Field;
import dev.elide.truffledata.bebop.BebopSchema.Member;
import dev.elide.truffledata.bebop.BebopSchema.MessageDef;
import dev.elide.truffledata.bebop.BebopSchema.StructDef;
import dev.elide.truffledata.bebop.BebopSchema.TaggedField;
import dev.elide.truffledata.bebop.BebopSchema.UnionDef;
import dev.elide.truffledata.bebop.BebopType.Scalar;
import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.OutputStreamWriter;
import java.lang.management.ManagementFactory;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.function.Supplier;

/**
 * Experiment 01 driver for the truffledata strict Bebop codec. JSON lines in, JSON lines out.
 *
 * <pre>
 *   fixtures                         run the pinned shared fixtures; report each outcome
 *   encode &lt;schema&gt; &lt;cases&gt;   {name, root, value, mode?} -&gt; {name, bytes | error}
 *   decode &lt;schema&gt; &lt;cases&gt;   {name, root, bytes} -&gt; {name, decode, validate, reference, value?}
 *   bench  &lt;schema&gt; &lt;cases&gt; &lt;reps&gt; &lt;warmup&gt;   timing samples per case
 * </pre>
 *
 * <p>Typed values are bebop-fixtures/1 values; host mapping uses truffledata's own fixture loader
 * ({@code FixtureFiles.host}). {@code mode} is {@code strict} (rules 0.11, the default) or
 * {@code general} (upstream-compatible encoder, used only to forge negative vectors).
 */
public final class Rote01Driver {
  static final String RULES = "rote-bebop-rules-0.11";
  static final BebopProfile STRICT = BebopProfile.rules011(RULES);

  public static void main(String[] args) throws Exception {
    BufferedWriter out = new BufferedWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8), 1 << 16);
    switch (args[0]) {
      case "fixtures" -> fixtures(out);
      case "encode" -> encode(Schema.load(args[1]), args[2], out);
      case "decode" -> decode(Schema.load(args[1]), args[2], out);
      case "bench" -> bench(Schema.load(args[1]), args[2], Integer.parseInt(args[3]), Integer.parseInt(args[4]), out);
      case "identity" -> {
        Schema s = Schema.load(args[1]);
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("profile", STRICT.identity());
        o.put("fingerprint", s.schema.fingerprint());
        Map<String, Object> roots = new LinkedHashMap<>();
        for (String r : s.roots) roots.put(r, BebopCodec.compile(s.schema, BebopType.ref(r), STRICT, BebopLimits.DEFAULT).identity());
        o.put("roots", roots);
        out.write(J.write(o));
        out.newLine();
      }
      default -> throw new IllegalArgumentException(args[0]);
    }
    out.flush();
  }

  // ------------------------------------------------------------------ schema

  record Schema(BebopSchema schema, List<String> roots) {
    static Schema load(String path) throws Exception {
      Map<?, ?> doc = (Map<?, ?>) J.parse(Files.readString(Path.of(path)));
      BebopSchema.Builder b = BebopSchema.builder();
      for (Object d : (List<?>) doc.get("definitions")) b.add(definition((Map<?, ?>) d));
      List<String> roots = new ArrayList<>();
      for (Object r : (List<?>) doc.get("roots")) roots.add((String) r);
      return new Schema(b.build(), roots);
    }
  }

  static Definition definition(Map<?, ?> d) {
    if (d.containsKey("enum")) {
      List<Member> m = new ArrayList<>();
      for (Object x : (List<?>) d.get("members")) {
        List<?> p = (List<?>) x;
        m.add(new Member((String) p.get(0), new BigInteger((String) p.get(1)).longValue()));
      }
      return new EnumDef((String) d.get("enum"), (Scalar) FixtureFiles.type(d.get("base")), m);
    }
    if (d.containsKey("struct")) {
      List<Field> f = new ArrayList<>();
      for (Object x : (List<?>) d.get("fields")) {
        List<?> p = (List<?>) x;
        f.add(new Field((String) p.get(0), FixtureFiles.type(p.get(1))));
      }
      return new StructDef((String) d.get("struct"), f);
    }
    if (d.containsKey("message")) {
      List<TaggedField> f = new ArrayList<>();
      for (Object x : (List<?>) d.get("fields")) {
        List<?> p = (List<?>) x;
        f.add(new TaggedField(((Long) p.get(0)).intValue(), (String) p.get(1), FixtureFiles.type(p.get(2))));
      }
      return new MessageDef((String) d.get("message"), f);
    }
    List<Branch> br = new ArrayList<>();
    for (Object x : (List<?>) d.get("branches")) {
      List<?> p = (List<?>) x;
      br.add(new Branch(((Long) p.get(0)).intValue(), (String) p.get(1), FixtureFiles.type(p.get(2))));
    }
    return new UnionDef((String) d.get("union"), br);
  }

  // ------------------------------------------------------------------ host -> typed JSON

  static Object typed(BebopSchema schema, BebopType type, Object v) {
    Map<String, Object> o = new LinkedHashMap<>();
    switch (type) {
      case Scalar s -> {
        switch (s) {
          case BOOL -> o.put("bool", v);
          case BYTE, INT8, INT16, UINT16, INT32, UINT32, INT64, INT128, UINT128 -> o.put("int", v.toString());
          case UINT64 -> o.put("int", Long.toUnsignedString((Long) v));
          case FLOAT16 -> {
            float f = (Float) v;
            o.put("bits", Float.isNaN(f) ? "7e00" : String.format("%04x", Float.floatToFloat16(f) & 0xFFFF));
          }
          case BFLOAT16 -> {
            float f = (Float) v;
            o.put("bits", Float.isNaN(f) ? "7fc0" : String.format("%04x", Float.floatToRawIntBits(f) >>> 16));
          }
          case FLOAT32 -> {
            float f = (Float) v;
            o.put("bits", Float.isNaN(f) ? "7fc00000" : String.format("%08x", Float.floatToRawIntBits(f)));
          }
          case FLOAT64 -> {
            double f = (Double) v;
            o.put("bits", Double.isNaN(f) ? "7ff8000000000000" : String.format("%016x", Double.doubleToRawLongBits(f)));
          }
          case STRING -> o.put("string", v);
          case UUID -> o.put("uuid", v.toString());
          case TIMESTAMP -> {
            BebopTimestamp t = (BebopTimestamp) v;
            o.put("timestamp", List.of(Long.toString(t.seconds()), Integer.toString(t.nanos()), Integer.toString(t.offsetMillis())));
          }
          case DURATION -> {
            BebopDuration t = (BebopDuration) v;
            o.put("duration", List.of(Long.toString(t.seconds()), Integer.toString(t.nanos())));
          }
        }
      }
      case BebopType.Refined r -> {
        return typed(schema, r.base(), v);
      }
      case BebopType.Array a -> {
        if (v instanceof byte[] b) o.put("bytes", HexFormat.of().formatHex(b));
        else o.put(a.set() ? "set" : "seq", list(schema, a.element(), (List<?>) v));
      }
      case BebopType.FixedArray f -> {
        if (v instanceof byte[] b) o.put("bytes", HexFormat.of().formatHex(b));
        else o.put("seq", list(schema, f.element(), (List<?>) v));
      }
      case BebopType.MapOf m -> {
        List<Object> entries = new ArrayList<>();
        for (Map.Entry<?, ?> e : ((Map<?, ?>) v).entrySet())
          entries.add(List.of(typed(schema, m.key(), e.getKey()), typed(schema, m.value(), e.getValue())));
        o.put("map", entries);
      }
      case BebopType.Ref ref -> {
        switch (schema.definition(ref.name())) {
          case EnumDef e -> o.put("int", v.toString());
          case StructDef s -> {
            BebopRecord r = (BebopRecord) v;
            List<Object> fs = new ArrayList<>();
            for (int i = 0; i < s.fields().size(); i++) fs.add(typed(schema, s.fields().get(i).type(), r.get(i)));
            o.put("record", fs);
          }
          case MessageDef m -> {
            BebopRecord r = (BebopRecord) v;
            List<Object> fs = new ArrayList<>();
            for (int i = 0; i < m.fields().size(); i++)
              fs.add(r.present(i) ? typed(schema, m.fields().get(i).type(), r.get(i)) : null);
            o.put("record", fs);
          }
          case UnionDef u -> {
            BebopUnion un = (BebopUnion) v;
            BebopType bt = null;
            for (Branch b : u.branches()) if (b.discriminator() == un.discriminator()) bt = b.type();
            o.put("union", List.of((long) un.discriminator(), bt == null
                ? Map.of("raw", HexFormat.of().formatHex((byte[]) un.value()))
                : typed(schema, bt, un.value())));
          }
          case null -> throw new IllegalArgumentException("unknown type " + ref.name());
        }
      }
    }
    return o;
  }

  static List<Object> list(BebopSchema schema, BebopType element, List<?> items) {
    List<Object> out = new ArrayList<>(items.size());
    for (Object x : items) out.add(typed(schema, element, x));
    return out;
  }

  // ------------------------------------------------------------------ outcomes

  static String outcome(Runnable r) {
    try {
      r.run();
      return "ok";
    } catch (BebopException e) {
      return e.kind().name().toLowerCase();
    }
  }

  static <T> Object attempt(Supplier<T> s) {
    try {
      return s.get();
    } catch (BebopException e) {
      return e.kind();
    }
  }

  static String hex(byte[] b) {
    return HexFormat.of().formatHex(b);
  }

  // ------------------------------------------------------------------ commands

  /** Every case of the pinned shared fixtures; Python judges the outcomes with its reference. */
  static void fixtures(BufferedWriter out) throws Exception {
    for (String file : FixtureFiles.NAMES) {
      FixtureFiles.File f = FixtureFiles.load(file);
      for (FixtureFiles.Case c : f.cases()) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("file", file);
        o.put("name", c.name());
        o.put("kind", c.kind());
        o.put("profile", f.profile().identity());
        if (c.kind().equals("duration-adapter")) {
          long s, n;
          if (c.host() instanceof BebopDuration d) {
            s = d.seconds();
            n = d.nanos();
          } else {
            List<?> p = (List<?>) c.host();
            s = (Long) p.get(0);
            n = (Long) p.get(1);
          }
          Object r = attempt(() -> BebopDuration.normalized(s, n));
          if (r instanceof Kind k) o.put("error", k.name().toLowerCase());
          else o.put("value", typed(f.schema(), Scalar.DURATION, r));
          out.write(J.write(o));
          out.newLine();
          continue;
        }
        BebopType root = c.root();
        BebopCodec codec = BebopCodec.compile(f.schema(), root, f.profile(), c.limits() == null ? BebopLimits.DEFAULT : c.limits());
        byte[] bytes = c.bytes();
        switch (c.kind()) {
          case "wire-accept", "wire-reject" -> {
            Object d = attempt(() -> codec.decode(bytes));
            o.put("decode", d instanceof Kind k ? k.name().toLowerCase() : "ok");
            if (!(d instanceof Kind)) {
              o.put("value", typed(f.schema(), root, d));
              Object re = attempt(() -> codec.encode(d));
              o.put("reencode", re instanceof Kind k ? k.name().toLowerCase() : hex((byte[]) re));
            }
            o.put("validate", outcome(() -> codec.validate(bytes)));
            o.put("reference", outcome(() -> codec.decodeReference(bytes)));
            o.put("open", outcome(() -> codec.open(bytes)));
            if (c.value() != null) {
              Object ev = attempt(() -> codec.encode(c.value()));
              o.put("encode_value", ev instanceof Kind k ? k.name().toLowerCase() : hex((byte[]) ev));
            }
          }
          case "host-normalize" -> {
            Object e = attempt(() -> codec.encode(c.host()));
            o.put("encode", e instanceof Kind k ? k.name().toLowerCase() : hex((byte[]) e));
            Object d = attempt(() -> codec.decode(bytes));
            if (!(d instanceof Kind)) o.put("value", typed(f.schema(), root, d));
          }
          case "host-reject" -> {
            Object e = attempt(() -> codec.encode(c.host()));
            o.put("encode", e instanceof Kind k ? k.name().toLowerCase() : hex((byte[]) e));
          }
          case "resource" ->
              o.put("outcome", outcome(c.operation().equals("decode") ? () -> codec.decode(bytes) : () -> codec.validate(bytes)));
          default -> throw new IllegalArgumentException(c.kind());
        }
        out.write(J.write(o));
        out.newLine();
      }
    }
  }

  static final Map<String, BebopCodec> CODECS = new java.util.HashMap<>();

  /**
   * Refuses repeated keys in a typed map before host mapping. truffledata's fixture loader builds
   * a {@code LinkedHashMap} from the pair list, which would silently keep the last entry; ASSURE-1
   * requires the refusal instead.
   */
  static Object host(Schema s, String root, Object typed) {
    distinctKeys(typed);
    return FixtureFiles.host(s.schema, BebopType.ref(root), typed);
  }

  static void distinctKeys(Object json) {
    if (json instanceof Map<?, ?> m) {
      if (m.get("map") instanceof List<?> pairs) {
        java.util.Set<String> seen = new java.util.HashSet<>();
        for (Object p : pairs)
          if (!seen.add(J.write(((List<?>) p).get(0)))) throw new IllegalArgumentException("map keys collapse to one key");
      }
      for (Object v : m.values()) distinctKeys(v);
    } else if (json instanceof List<?> l) {
      for (Object v : l) distinctKeys(v);
    }
  }

  static BebopCodec codec(Schema s, String root, BebopProfile profile) {
    return CODECS.computeIfAbsent(
        root + "/" + profile.identity(),
        k -> BebopCodec.compile(s.schema, BebopType.ref(root), profile, BebopLimits.DEFAULT));
  }

  static void encode(Schema s, String cases, BufferedWriter out) throws Exception {
    try (BufferedReader in = Files.newBufferedReader(Path.of(cases))) {
      for (String line; (line = in.readLine()) != null; ) {
        Map<?, ?> c = (Map<?, ?>) J.parse(line);
        String root = (String) c.get("root");
        BebopProfile profile = "general".equals(c.get("mode")) ? BebopProfile.GENERAL : STRICT;
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("name", c.get("name"));
        try {
          Object host = host(s, root, c.get("value"));
          o.put("bytes", hex(codec(s, root, profile).encode(host)));
        } catch (BebopException e) {
          o.put("error", e.kind().name().toLowerCase());
          o.put("why", e.getMessage());
        } catch (RuntimeException e) {
          // The fixture loader's own host mapping refused the typed value.
          o.put("error", "value");
          o.put("why", "host mapping: " + e);
        }
        out.write(J.write(o));
        out.newLine();
      }
    }
  }

  static void decode(Schema s, String cases, BufferedWriter out) throws Exception {
    try (BufferedReader in = Files.newBufferedReader(Path.of(cases))) {
      for (String line; (line = in.readLine()) != null; ) {
        Map<?, ?> c = (Map<?, ?>) J.parse(line);
        String root = (String) c.get("root");
        BebopCodec codec = codec(s, root, STRICT);
        byte[] bytes = HexFormat.of().parseHex((String) c.get("bytes"));
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("name", c.get("name"));
        Object d = attempt(() -> codec.decode(bytes));
        o.put("decode", d instanceof Kind k ? k.name().toLowerCase() : "ok");
        o.put("validate", outcome(() -> codec.validate(bytes)));
        o.put("reference", outcome(() -> codec.decodeReference(bytes)));
        if (!(d instanceof Kind)) o.put("value", typed(s.schema, BebopType.ref(root), d));
        out.write(J.write(o));
        out.newLine();
      }
    }
  }

  // ------------------------------------------------------------------ measurement

  static final com.sun.management.ThreadMXBean THREADS =
      (com.sun.management.ThreadMXBean) ManagementFactory.getThreadMXBean();

  static long allocated() {
    return THREADS.getCurrentThreadAllocatedBytes();
  }

  static volatile Object sink;

  /** Direct access through the codec's in-place views on an already validated document. */
  static long query(BebopDocument doc, String root, Map<?, ?> q) {
    String kind = (String) q.get("kind");
    switch (root + "/" + kind) {
      case "Unit/line-sum", "RefLeaf/line-sum" -> {
        BebopSpan span = root.equals("Unit") ? doc.span("references", "line") : doc.span("line");
        if (span == null) return -1;
        long sum = 0;
        for (int i = 0, n = span.count(); i < n; i++) sum += span.getLong(i);
        return sum;
      }
      case "Unit/decl-docs" -> {
        String target = (String) q.get("path");
        Object decls = doc.row().get(1);
        if (decls instanceof Missing) return -2;
        BebopArray arr = (BebopArray) decls;
        for (int i = 0, n = arr.size(); i < n; i++) {
          BebopRow d = (BebopRow) arr.get(i);
          if (target.equals(d.get(0))) {
            Object docs = d.get(2);
            return docs instanceof String str ? utf8Length(str) : -1;
          }
        }
        return -2;
      }
      case "Probe/float-sum" -> {
        BebopSpan span = doc.span("floats");
        if (span == null) return -1;
        long sum = 0;
        for (int i = 0, n = span.count(); i < n; i++) sum += Double.doubleToRawLongBits(span.getDouble(i)) >>> 32;
        return sum;
      }
      default -> {
        return -3;
      }
    }
  }

  static long utf8Length(String s) {
    long n = 0;
    for (int i = 0; i < s.length(); i++) {
      char ch = s.charAt(i);
      if (ch < 0x80) n += 1;
      else if (ch < 0x800) n += 2;
      else if (Character.isHighSurrogate(ch)) {
        n += 4;
        i++;
      } else n += 3;
    }
    return n;
  }

  static void bench(Schema s, String cases, int reps, int warmup, BufferedWriter out) throws Exception {
    try (BufferedReader in = Files.newBufferedReader(Path.of(cases))) {
      for (String line; (line = in.readLine()) != null; ) {
        Map<?, ?> c = (Map<?, ?>) J.parse(line);
        String root = (String) c.get("root");
        BebopCodec codec = codec(s, root, STRICT);
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("name", c.get("name"));
        Object host;
        byte[] bytes;
        try {
          host = host(s, root, c.get("value"));
          bytes = codec.encode(host);
        } catch (RuntimeException e) {
          o.put("error", e instanceof BebopException b ? b.kind().name().toLowerCase() : "value");
          o.put("why", e.getMessage());
          out.write(J.write(o));
          out.newLine();
          continue;
        }
        Map<?, ?> q = (Map<?, ?>) c.get("query");
        Map<String, List<Long>> samples = new TreeMap<>();
        Map<String, Long> allocs = new TreeMap<>();
        long answer = 0;
        for (int rep = 0; rep < warmup + reps; rep++) {
          long a0 = allocated(), t0 = System.nanoTime();
          byte[] enc = codec.encode(host);
          long t1 = System.nanoTime(), a1 = allocated();
          codec.validate(bytes);
          long t2 = System.nanoTime(), a2 = allocated();
          Object dec = codec.decode(bytes);
          long t3 = System.nanoTime(), a3 = allocated();
          Object ref = codec.decodeReference(bytes);
          long t4 = System.nanoTime(), a4 = allocated();
          BebopDocument doc = codec.adopt(bytes);
          long t5 = System.nanoTime(), a5 = allocated();
          if (q != null) answer = query(doc, root, q);
          long t6 = System.nanoTime();
          sink = enc;
          sink = dec;
          sink = ref;
          if (rep == warmup && !java.util.Arrays.equals(enc, bytes)) throw new IllegalStateException("non-deterministic encoding");
          if (rep < warmup) continue;
          if (rep == warmup) {
            allocs.put("encode", a1 - a0);
            allocs.put("validate", a2 - a1);
            allocs.put("decode", a3 - a2);
            allocs.put("reference", a4 - a3);
            allocs.put("open", a5 - a4);
          }
          add(samples, "encode", t1 - t0);
          add(samples, "validate", t2 - t1);
          add(samples, "decode", t3 - t2);
          add(samples, "reference", t4 - t3);
          add(samples, "open", t5 - t4);
          add(samples, "access", q == null ? 0 : t6 - t5);
        }
        o.put("bytes", (long) bytes.length);
        o.put("samples_ns", samples);
        o.put("alloc_bytes", allocs);
        o.put("answer", Long.toString(answer));
        out.write(J.write(o));
        out.newLine();
        out.flush();
      }
    }
  }

  static void add(Map<String, List<Long>> m, String k, long v) {
    m.computeIfAbsent(k, x -> new ArrayList<>()).add(v);
  }

  // ------------------------------------------------------------------ JSON

  /** Minimal JSON for the driver protocol: objects, arrays, strings, integers, literals. */
  static final class J {
    private final String s;
    private int at;

    private J(String s) {
      this.s = s;
    }

    static Object parse(String text) {
      return new J(text).value();
    }

    private char peek() {
      while (Character.isWhitespace(s.charAt(at))) at++;
      return s.charAt(at);
    }

    private Object value() {
      char c = peek();
      if (c == '{') {
        at++;
        Map<String, Object> m = new LinkedHashMap<>();
        while (peek() != '}') {
          String k = (String) value();
          peek();
          at++; // ':'
          m.put(k, value());
          if (peek() == ',') at++;
        }
        at++;
        return m;
      }
      if (c == '[') {
        at++;
        List<Object> l = new ArrayList<>();
        while (peek() != ']') {
          l.add(value());
          if (peek() == ',') at++;
        }
        at++;
        return l;
      }
      if (c == '"') {
        at++;
        StringBuilder b = new StringBuilder();
        while (true) {
          char ch = s.charAt(at++);
          if (ch == '"') break;
          if (ch != '\\') {
            b.append(ch);
            continue;
          }
          char e = s.charAt(at++);
          switch (e) {
            case 'n' -> b.append('\n');
            case 't' -> b.append('\t');
            case 'r' -> b.append('\r');
            case 'b' -> b.append('\b');
            case 'f' -> b.append('\f');
            case 'u' -> {
              b.append((char) Integer.parseInt(s.substring(at, at + 4), 16));
              at += 4;
            }
            default -> b.append(e);
          }
        }
        return b.toString();
      }
      int start = at;
      while (at < s.length() && ",]} \n\r\t".indexOf(s.charAt(at)) < 0) at++;
      String tok = s.substring(start, at);
      return switch (tok) {
        case "true" -> Boolean.TRUE;
        case "false" -> Boolean.FALSE;
        case "null" -> null;
        default -> Long.parseLong(tok);
      };
    }

    static String write(Object v) {
      StringBuilder b = new StringBuilder();
      write(b, v);
      return b.toString();
    }

    private static void write(StringBuilder b, Object v) {
      switch (v) {
        case null -> b.append("null");
        case Map<?, ?> m -> {
          b.append('{');
          boolean first = true;
          for (Map.Entry<?, ?> e : m.entrySet()) {
            if (!first) b.append(',');
            first = false;
            write(b, e.getKey().toString());
            b.append(':');
            write(b, e.getValue());
          }
          b.append('}');
        }
        case List<?> l -> {
          b.append('[');
          for (int i = 0; i < l.size(); i++) {
            if (i > 0) b.append(',');
            write(b, l.get(i));
          }
          b.append(']');
        }
        case String str -> {
          b.append('"');
          for (int i = 0; i < str.length(); i++) {
            char ch = str.charAt(i);
            switch (ch) {
              case '"' -> b.append("\\\"");
              case '\\' -> b.append("\\\\");
              default -> {
                if (ch < 0x20 || ch >= 0x7f) b.append(String.format("\\u%04x", (int) ch));
                else b.append(ch);
              }
            }
          }
          b.append('"');
        }
        case Boolean bool -> b.append(bool);
        case Kind k -> write(b, k.name().toLowerCase());
        default -> b.append(v);
      }
    }
  }
}

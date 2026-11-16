package rote11.jvm;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.classfile.ClassFile;
import java.lang.classfile.ClassModel;
import java.lang.classfile.ClassTransform;
import java.lang.classfile.CodeModel;
import java.lang.classfile.MethodTransform;
import java.lang.classfile.attribute.SourceDebugExtensionAttribute;
import java.lang.management.ManagementFactory;
import java.lang.management.ThreadMXBean;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import java.util.zip.ZipOutputStream;

/**
 * Producer side: an ABI stub jar per release, the JVM's analyzer-consumable
 * interface artifact (what the JDK's ct.sym is for the platform).
 *
 * Every class file (base and META-INF/versions/N) is rewritten with the JDK
 * class-file API: method Code attributes and SourceDebugExtension are dropped
 * and the constant pool is rebuilt, so only signature-level content remains
 * (access flags, names, descriptors, Signature, ConstantValue, Exceptions,
 * annotations including @kotlin.Metadata, InnerClasses, NestHost/Members,
 * PermittedSubclasses, Record, MethodParameters, module-info). Kept non-class
 * entries: META-INF/MANIFEST.MF (Multi-Release), *.kotlin_module, and
 * *.kotlin_builtins (kotlin-stdlib's serialized built-in declarations, which
 * kotlinc reads from the classpath; without them it reports every built-in
 * type as inaccessible). Everything
 * else (resources, code) is dropped. Output is deterministic: sorted entries,
 * fixed timestamps, stored with a fixed compression level.
 *
 * Usage: StubJar <request.tsv> <result.json>
 *   request lines: <release-id> TAB <input jar> TAB <output jar>
 * Per-release CPU is the generating thread's CPU time; process start-up is
 * reported separately (amortized by batching, as a registry job would).
 */
public final class StubJar {
    private static final long FIXED_TIME = 315532800000L; // 1980-01-01, the zip epoch

    public static void main(String[] args) throws Exception {
        ThreadMXBean mx = ManagementFactory.getThreadMXBean();
        long startupCpu = mx.getCurrentThreadCpuTime();
        List<String> lines = Files.readAllLines(Path.of(args[0]), StandardCharsets.UTF_8);
        StringBuilder out = new StringBuilder("{\"startup_thread_cpu_ns\":" + startupCpu + ",\"releases\":[");
        boolean first = true;
        for (String line : lines) {
            if (line.isBlank()) continue;
            String[] f = line.split("\t");
            long c0 = mx.getCurrentThreadCpuTime();
            long w0 = System.nanoTime();
            Map<String, Object> r = stub(Path.of(f[1]), Path.of(f[2]));
            r.put("cpu_ns", mx.getCurrentThreadCpuTime() - c0);
            r.put("wall_ns", System.nanoTime() - w0);
            r.put("release", f[0]);
            if (!first) out.append(',');
            first = false;
            out.append(json(r));
        }
        out.append("]}");
        Files.writeString(Path.of(args[1]), out.toString(), StandardCharsets.UTF_8);
    }

    static Map<String, Object> stub(Path in, Path outJar) throws IOException {
        ClassFile cf = ClassFile.of(ClassFile.ConstantPoolSharingOption.NEW_POOL,
                ClassFile.StackMapsOption.DROP_STACK_MAPS);
        ClassTransform strip = ClassTransform.dropping(e -> e instanceof SourceDebugExtensionAttribute)
                .andThen(ClassTransform.transformingMethods(MethodTransform.dropping(e -> e instanceof CodeModel)));
        TreeMap<String, byte[]> entries = new TreeMap<>();
        int classes = 0, inEntries = 0, dropped = 0, failed = 0;
        long inClassBytes = 0;
        try (ZipFile z = new ZipFile(in.toFile())) {
            var it = z.entries();
            while (it.hasMoreElements()) {
                ZipEntry e = it.nextElement();
                if (e.isDirectory()) continue;
                inEntries++;
                String n = e.getName();
                byte[] data;
                try (InputStream s = z.getInputStream(e)) {
                    data = s.readAllBytes();
                }
                if (n.endsWith(".class")) {
                    inClassBytes += data.length;
                    try {
                        ClassModel m = cf.parse(data);
                        entries.put(n, cf.transformClass(m, strip));
                        classes++;
                    } catch (IllegalArgumentException ex) {
                        // Unparseable class file: kept verbatim so the stub never loses an
                        // entry the consumer's compiler could see; counted.
                        entries.put(n, data);
                        failed++;
                    }
                } else if (n.equals("META-INF/MANIFEST.MF") || n.endsWith(".kotlin_module")
                        || n.endsWith(".kotlin_builtins")) {
                    entries.put(n, data);
                } else {
                    dropped++;
                }
            }
        }
        Files.createDirectories(outJar.getParent());
        Path tmp = outJar.resolveSibling(outJar.getFileName() + ".tmp");
        try (OutputStream fo = Files.newOutputStream(tmp); ZipOutputStream zo = new ZipOutputStream(fo)) {
            zo.setLevel(6);
            for (var en : entries.entrySet()) {
                ZipEntry ze = new ZipEntry(en.getKey());
                ze.setTime(FIXED_TIME);
                zo.putNextEntry(ze);
                zo.write(en.getValue());
                zo.closeEntry();
            }
        }
        Files.move(tmp, outJar, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
        Map<String, Object> r = new TreeMap<>();
        r.put("input_bytes", Files.size(in));
        r.put("input_entries", inEntries);
        r.put("input_class_bytes", inClassBytes);
        r.put("classes", classes);
        r.put("unparsed_classes_kept", failed);
        r.put("dropped_entries", dropped);
        r.put("stub_bytes", Files.size(outJar));
        r.put("stub_sha256", sha256(outJar));
        return r;
    }

    static String sha256(Path p) throws IOException {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest(Files.readAllBytes(p)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    static String json(Map<String, Object> m) {
        StringBuilder b = new StringBuilder("{");
        boolean first = true;
        for (var e : m.entrySet()) {
            if (!first) b.append(',');
            first = false;
            b.append('"').append(e.getKey()).append("\":");
            Object v = e.getValue();
            if (v instanceof Number) b.append(v);
            else b.append('"').append(v.toString().replace("\\", "\\\\").replace("\"", "\\\"")).append('"');
        }
        return b.append('}').toString();
    }

    private StubJar() {}
}

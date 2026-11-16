package rote11.jvm;

import java.io.BufferedReader;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import javax.lang.model.element.Modifier;
import javax.lang.model.element.NestingKind;
import javax.tools.FileObject;
import javax.tools.ForwardingJavaFileManager;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileManager;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;

/**
 * Client side, round 2 of 11/interface: javac over item-addressed stub pages fetched on demand.
 *
 * The stock compiler (javax.tools) runs with a file manager whose class path is the
 * closure's published stub *directories* (every entry name and the page that holds it),
 * already in the client cache. A class file's bytes are read from its page only when
 * javac opens it. A page not yet in the cache is requested from the parent process,
 * which stands in for the network: this process writes {@code FETCH <jar> <page>} to
 * stdout and blocks until the parent answers {@code OK} on stdin, having fetched,
 * sha256-verified and decompressed the page into the cache. Each request is one
 * sequential round trip. Multi-release selection follows javac's rule for jars
 * (highest META-INF/versions/k with k <= --release).
 *
 * Usage: PagedJavac <cache dir> <release> <jar count> -- <javac options and files>
 *   cache dir holds dir-<i>.tsv (entry TAB page per line) and page-<i>-<p>.bin
 *   (entries as {@code name\n<length>\n<bytes>}), plus jar-<i>.path naming the URI
 *   path reported for jar i (so origins map to releases as for a real jar).
 */
public final class PagedJavac {
    private record Entry(int jar, String name, int page) {}

    private final Path cache;
    private final int release;
    private final BufferedReader in;
    private final PrintStream out;
    private final List<String> jarPaths = new ArrayList<>();
    /** package (dotted) -> simple binary name -> selected entry. */
    private final Map<String, Map<String, Entry>> packages = new HashMap<>();
    private final Map<String, byte[]> loaded = new HashMap<>();
    private final java.util.HashSet<String> pagesLoaded = new java.util.HashSet<>();
    int fetches;

    PagedJavac(Path cache, int release, int jars, BufferedReader in, PrintStream out) throws IOException {
        this.cache = cache;
        this.release = release;
        this.in = in;
        this.out = out;
        for (int i = 0; i < jars; i++) {
            jarPaths.add(Files.readString(cache.resolve("jar-" + i + ".path")).strip());
            Map<String, int[]> chosen = new TreeMap<>(); // class path -> {version, page}
            Map<String, String> chosenName = new HashMap<>();
            for (String line : Files.readAllLines(cache.resolve("dir-" + i + ".tsv"))) {
                if (line.isEmpty()) continue;
                int tab = line.lastIndexOf('\t');
                String name = line.substring(0, tab);
                int page = Integer.parseInt(line.substring(tab + 1));
                if (!name.endsWith(".class") || name.endsWith("module-info.class")) continue;
                int version = 0;
                String cls = name;
                if (name.startsWith("META-INF/versions/")) {
                    String rest = name.substring("META-INF/versions/".length());
                    int slash = rest.indexOf('/');
                    try {
                        version = Integer.parseInt(rest.substring(0, slash));
                    } catch (NumberFormatException e) {
                        continue;
                    }
                    if (version > release) continue;
                    cls = rest.substring(slash + 1);
                } else if (name.startsWith("META-INF/")) {
                    continue;
                }
                int[] prev = chosen.get(cls);
                if (prev == null || version > prev[0]) {
                    chosen.put(cls, new int[] {version, page});
                    chosenName.put(cls, name);
                }
            }
            for (var e : chosen.entrySet()) {
                String cls = e.getKey();
                int slash = cls.lastIndexOf('/');
                String pkg = slash < 0 ? "" : cls.substring(0, slash).replace('/', '.');
                String simple = cls.substring(slash + 1, cls.length() - ".class".length());
                // Classpath order: the first jar that defines a class wins, as for javac.
                packages.computeIfAbsent(pkg, k -> new TreeMap<>())
                        .putIfAbsent(simple, new Entry(i, chosenName.get(cls), e.getValue()[1]));
            }
        }
    }

    byte[] bytes(Entry e) throws IOException {
        String key = e.jar() + "\t" + e.name();
        byte[] b = loaded.get(key);
        if (b != null) return b;
        String pk = e.jar() + "-" + e.page();
        Path page = cache.resolve("page-" + pk + ".bin");
        if (!Files.isRegularFile(page)) {
            out.println("FETCH " + e.jar() + " " + e.page());
            out.flush();
            fetches++;
            String reply = in.readLine();
            if (reply == null || !reply.equals("OK")) throw new IOException("page fetch refused: " + reply);
        }
        if (pagesLoaded.add(pk)) {
            byte[] raw = Files.readAllBytes(page);
            int pos = 0;
            while (pos < raw.length) {
                int nl = indexOf(raw, pos);
                String name = new String(raw, pos, nl - pos, StandardCharsets.UTF_8);
                int nl2 = indexOf(raw, nl + 1);
                int n = Integer.parseInt(new String(raw, nl + 1, nl2 - nl - 1, StandardCharsets.US_ASCII));
                byte[] data = java.util.Arrays.copyOfRange(raw, nl2 + 1, nl2 + 1 + n);
                loaded.put(e.jar() + "\t" + name, data);
                pos = nl2 + 1 + n;
            }
        }
        b = loaded.get(key);
        if (b == null) throw new IOException("entry not in its page: " + e.name());
        return b;
    }

    private static int indexOf(byte[] a, int from) {
        for (int i = from; i < a.length; i++) if (a[i] == '\n') return i;
        throw new IllegalStateException("truncated page");
    }

    final class PagedFile extends SimpleJavaFileObject {
        final Entry entry;
        final String binaryName;

        private final URI jarUri;

        PagedFile(Entry entry, String binaryName) {
            // SimpleJavaFileObject needs a hierarchical URI; the reported one names the entry
            // inside its jar, as javac's own jar file objects do (origins map to releases).
            super(Path.of(jarPaths.get(entry.jar())).resolve(entry.name()).toUri(), Kind.CLASS);
            this.jarUri = URI.create("jar:" + Path.of(jarPaths.get(entry.jar())).toUri() + "!/" + entry.name());
            this.entry = entry;
            this.binaryName = binaryName;
        }

        @Override
        public URI toUri() {
            return jarUri;
        }

        @Override
        public String getName() {
            return toString();
        }

        @Override
        public InputStream openInputStream() throws IOException {
            return new ByteArrayInputStream(bytes(entry));
        }

        @Override
        public NestingKind getNestingKind() {
            return null;
        }

        @Override
        public Modifier getAccessLevel() {
            return null;
        }

        @Override
        public String toString() {
            return jarPaths.get(entry.jar()) + "(" + entry.name() + ")";
        }
    }

    final class Manager extends ForwardingJavaFileManager<StandardJavaFileManager> {
        Manager(StandardJavaFileManager std) {
            super(std);
        }

        private PagedFile file(String pkg, String simple, Entry e) {
            return new PagedFile(e, pkg.isEmpty() ? simple : pkg + "." + simple);
        }

        @Override
        public Iterable<JavaFileObject> list(Location location, String packageName, Set<JavaFileObject.Kind> kinds,
                                             boolean recurse) throws IOException {
            if (location != StandardLocation.CLASS_PATH) return super.list(location, packageName, kinds, recurse);
            List<JavaFileObject> res = new ArrayList<>();
            if (!kinds.contains(JavaFileObject.Kind.CLASS)) return res;
            for (var pe : packages.entrySet()) {
                String p = pe.getKey();
                boolean match = p.equals(packageName)
                        || (recurse && (packageName.isEmpty() || p.startsWith(packageName + ".")));
                if (!match) continue;
                for (var ce : pe.getValue().entrySet()) res.add(file(p, ce.getKey(), ce.getValue()));
            }
            return res;
        }

        @Override
        public String inferBinaryName(Location location, JavaFileObject file) {
            if (file instanceof PagedFile pf) return pf.binaryName;
            return super.inferBinaryName(location, file);
        }

        @Override
        public boolean hasLocation(Location location) {
            return location == StandardLocation.CLASS_PATH || super.hasLocation(location);
        }

        @Override
        public JavaFileObject getJavaFileForInput(Location location, String className, JavaFileObject.Kind kind)
                throws IOException {
            if (location != StandardLocation.CLASS_PATH) return super.getJavaFileForInput(location, className, kind);
            if (kind != JavaFileObject.Kind.CLASS) return null;
            int dot = className.lastIndexOf('.');
            String pkg = dot < 0 ? "" : className.substring(0, dot);
            String simple = className.substring(dot + 1);
            Entry e = packages.getOrDefault(pkg, Map.of()).get(simple);
            return e == null ? null : file(pkg, simple, e);
        }

        @Override
        public boolean isSameFile(FileObject a, FileObject b) {
            if (a instanceof PagedFile || b instanceof PagedFile) return a.toUri().equals(b.toUri());
            return super.isSameFile(a, b);
        }

        @Override
        public boolean contains(Location location, FileObject fo) throws IOException {
            if (fo instanceof PagedFile) return location == StandardLocation.CLASS_PATH;
            return super.contains(location, fo);
        }
    }

    public static void main(String[] args) throws Exception {
        Path cache = Path.of(args[0]);
        int release = Integer.parseInt(args[1]);
        int jars = Integer.parseInt(args[2]);
        if (!args[3].equals("--")) throw new IllegalArgumentException("expected --");
        List<String> options = new ArrayList<>();
        List<String> files = new ArrayList<>();
        for (int i = 4; i < args.length; i++) {
            String a = args[i];
            if (a.startsWith("@")) {
                for (String f : Files.readAllLines(Path.of(a.substring(1)))) if (!f.isBlank()) files.add(f);
            } else {
                options.add(a);
            }
        }
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintStream protocol = new PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out), true,
                StandardCharsets.UTF_8);
        System.setOut(System.err); // javac's own output must not reach the protocol channel
        PagedJavac pj = new PagedJavac(cache, release, jars, in, protocol);
        JavaCompiler javac = ToolProvider.getSystemJavaCompiler();
        StandardJavaFileManager std = javac.getStandardFileManager(null, null, StandardCharsets.UTF_8);
        std.setLocation(StandardLocation.CLASS_PATH, List.of());
        Manager fm = pj.new Manager(std);
        var units = std.getJavaFileObjectsFromStrings(files);
        boolean ok = javac.getTask(null, fm, null, options, null, units).call();
        protocol.println("DONE " + pj.fetches);
        protocol.flush();
        System.exit(ok ? 0 : 1);
    }
}

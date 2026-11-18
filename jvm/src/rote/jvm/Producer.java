package rote.jvm;

import static rote.jvm.ReleaseIndex.ARTIFACT;
import static rote.jvm.ReleaseIndex.FACTS;
import static rote.jvm.ReleaseIndex.FORMAT;
import static rote.jvm.ReleaseIndex.RELEASE;
import static rote.jvm.ReleaseIndex.STUB;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.sun.source.util.JavacTask;
import java.io.IOException;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.jar.JarFile;
import java.util.zip.ZipFile;
import javax.tools.StandardJavaFileManager;
import javax.tools.StandardLocation;
import javax.tools.ToolProvider;
import rote11.jvm.OwnDecls;
import rote11.jvm.StubJar;

/** Builds whole-release JVM attachments for a binary and its ordered producer classpath. */
public final class Producer {
  /** Write the index atomically. A null sources path selects binary-only production. */
  public static void produce(Path binary, Path sources, Path output, List<Path> dependencies) throws Exception {
    Path work = Files.createTempDirectory("rote-produce-");
    try {
      // Stable paths and byte identities for the full extraction, even if the input is replaced.
      Path jar = snapshot(binary, work.resolve("artifact.jar"));
      checkRelease(jar);
      Path srcJar = sources == null ? null : snapshot(sources, work.resolve("sources.jar"));
      String sha = Archives.digest(jar);
      Path root = Files.createDirectory(work.resolve("sources"));
      boolean hasKotlin = srcJar != null && extractSources(srcJar, root);
      var cp = new ArrayList<Path>();
      cp.add(jar);
      JsonArray cpIds = new JsonArray();
      Map<Path, String> identities = new HashMap<>();
      identities.put(jar, sha);
      for (Path dependency : dependencies) {
        Path dep = snapshot(dependency, work.resolve("dep-" + cp.size() + ".jar"));
        checkRelease(dep);
        String id = Archives.digest(dep);
        if (identities.containsValue(id)) throw new IOException("Duplicate artifact on producer classpath: " + id);
        identities.put(dep, id);
        cp.add(dep);
        cpIds.add(id);
      }
      Path binaryFacts = work.resolve("binary.json");
      ClassFacts.main(new String[]{jar.toString(), RELEASE, binaryFacts.toString()});
      JsonObject raw = readObject(binaryFacts);
      if (!raw.getAsJsonArray("kotlin_metadata_errors").isEmpty()) throw new IOException("Unsupported Kotlin metadata");
      JsonObject facts = new JsonObject();
      facts.addProperty("format", FORMAT);
      facts.addProperty("release", RELEASE);
      facts.addProperty("artifact", sha);
      facts.addProperty("sources", srcJar == null ? null : Archives.digest(srcJar));
      facts.add("classpath", cpIds);
      facts.add("declarations", raw.getAsJsonObject("declarations"));
      facts.add("exports", raw.getAsJsonObject("exports"));
      List<Path> java = javaSources(root);
      boolean javaOnly = !java.isEmpty() && !hasKotlin && raw.get("kotlin_classes").getAsInt() == 0;
      Path refs = work.resolve("references.json");
      boolean javaReferences = false;
      if (javaOnly) {
        compile(root, java, cp, work, refs, false);
        javaReferences = SourceMatch.matches(jar, work.resolve("classes"));
      }
      facts.addProperty("javaReferences", javaReferences);
      String sourceStatus = srcJar == null ? "no-sources" : "unsupported-source-set";
      if (javaOnly) sourceStatus = javaReferences ? "matched-java" : "bytecode-mismatch";
      facts.addProperty("sourceStatus", sourceStatus);
      if (javaReferences) {
        Path docPath = work.resolve("docs.json");
        var javadoc = ToolProvider.getSystemDocumentationTool();
        try (var fm = javadoc.getStandardFileManager(null, Locale.ROOT, StandardCharsets.UTF_8)) {
          configure(fm, cp);
          var task = javadoc.getTask(null, fm, null, RoteDoclet.class, List.of(
              "--release", RELEASE, "-quiet", "-rote-root", root.toString(), "-rote-out", docPath.toString()),
              fm.getJavaFileObjectsFromPaths(java));
          if (!task.call()) throw new IOException("Java documentation extraction failed");
        }
        JsonObject docs = readObject(docPath).getAsJsonObject("elements");
        for (var entry : facts.getAsJsonObject("declarations").entrySet()) {
          if (docs.has(entry.getKey())) entry.getValue().getAsJsonObject().add("source", docs.get(entry.getKey()));
        }
        JsonObject result = readObject(refs);
        List<String> origins = new ArrayList<>();
        for (JsonElement e : result.getAsJsonArray("origins")) origins.add(origin(e.getAsString(), identities, sha));
        for (JsonElement e : result.getAsJsonArray("occurrences")) {
          JsonArray row = e.getAsJsonArray();
          row.set(6, new com.google.gson.JsonPrimitive(origins.get(row.get(6).getAsInt())));
        }
        facts.addProperty("unresolvedJavaReferences", origins.contains("unresolved"));
        JsonArray rows = result.getAsJsonArray("occurrences");
        rows.asList().sort(Comparator.comparing(row -> row.getAsJsonArray().get(4).getAsString()));
        facts.addProperty("referenceOrder", "target");
        facts.add("references", rows);
        JsonObject digests = new JsonObject();
        for (Path file : java) digests.addProperty(root.relativize(file).toString().replace(file.getFileSystem().getSeparator(), "/"), Archives.digest(file));
        facts.add("sourceDigests", digests);
      }
      Path stub = work.resolve("abi.jar");
      Path request = work.resolve("stub.tsv");
      Path report = work.resolve("stub.json");
      Files.writeString(request, sha + "\t" + jar + "\t" + stub + "\n");
      StubJar.main(new String[]{request.toString(), report.toString()});
      if (readObject(report).getAsJsonArray("releases").get(0).getAsJsonObject()
          .get("unparsed_classes_kept").getAsInt() != 0) throw new IOException("Could not generate ABI stub");
      Archives.write(output, Map.of(ARTIFACT, Archives.utf8(sha + "\n"), FACTS, Archives.utf8(facts.toString()),
          STUB, Archives.canonicalStub(stub, work)));
    } finally {
      Archives.clean(work);
    }
  }

  /** Extract the Java source set and report whether it shares the release with Kotlin. */
  private static boolean extractSources(Path srcJar, Path root) throws IOException {
    boolean hasKotlin = false;
    try (var zip = new ZipFile(srcJar.toFile())) {
      Archives.validate(zip);
      for (var it = zip.entries(); it.hasMoreElements();) {
        var e = it.nextElement();
        if (e.isDirectory()) continue;
        String name = e.getName();
        if (name.endsWith(".kt")) hasKotlin = true;
        if (!name.endsWith(".java")) continue;
        // This campaign has one flat source set. Refuse versioned Java overlays.
        if (name.startsWith("META-INF/versions/")) throw new IOException("Unsupported multi-release sources");
        Path file = root.resolve(name);
        Files.createDirectories(file.getParent());
        byte[] bytes = Archives.bytes(zip, e);
        Archives.decode(bytes);
        Files.write(file, bytes, StandardOpenOption.CREATE_NEW);
      }
    }
    return hasKotlin;
  }

  private static Path snapshot(Path source, Path dest) throws IOException {
    if (Files.size(source) > Archives.ARCHIVE_BYTES) throw new IOException("Archive exceeds size limit: " + source);
    Files.copy(source, dest);
    Archives.checkClasspathJar(dest);
    return dest;
  }

  private static void checkRelease(Path path) throws IOException {
    try (var zip = new JarFile(path.toFile(), false, ZipFile.OPEN_READ, Runtime.Version.parse(RELEASE))) {
      for (var entry : zip.versionedStream().filter(e -> e.getName().endsWith(".class")).toList()) {
        try (var in = new java.io.DataInputStream(zip.getInputStream(entry))) {
          if (in.readInt() != java.lang.classfile.ClassFile.MAGIC_NUMBER) throw new IOException("Invalid class file");
          int minor = in.readUnsignedShort();
          int major = in.readUnsignedShort();
          if (major > java.lang.classfile.ClassFile.JAVA_21_VERSION || minor == 65535) {
            throw new IOException("Class outside target release " + RELEASE + ": " + entry.getName());
          }
        }
      }
    }
  }

  private static String origin(String uri, Map<Path, String> identities, String self) throws IOException {
    if (uri.equals("self-source")) return self;
    if (uri.equals("unresolved")) return uri;
    if (uri.startsWith("jrt:") || uri.equals("builtin")) return "platform";
    if (uri.startsWith("jar:") && uri.contains("!/")) {
      Path jar = Path.of(URI.create(uri.substring(4, uri.indexOf("!/"))));
      if (jar.equals(Path.of(System.getProperty("java.home"), "lib", "ct.sym"))) return "platform";
      if (identities.containsKey(jar)) return identities.get(jar);
    }
    throw new IOException("Reference target outside the producer classpath: " + uri);
  }

  static List<Path> javaSources(Path root) throws IOException {
    try (var stream = Files.walk(root)) {
      return stream.filter(Files::isRegularFile).filter(p -> p.toString().endsWith(".java")).sorted().toList();
    }
  }

  static void compile(Path root, List<Path> java, List<Path> cp, Path work, Path out, boolean own) throws IOException {
    var javac = ToolProvider.getSystemJavaCompiler();
    try (var fm = javac.getStandardFileManager(null, Locale.ROOT, StandardCharsets.UTF_8)) {
      configure(fm, cp);
      fm.setLocationFromPaths(StandardLocation.CLASS_OUTPUT, List.of(Files.createDirectory(work.resolve("classes"))));
      var task = (JavacTask) javac.getTask(null, fm, null, List.of("-proc:none", "--release", RELEASE),
          null, fm.getJavaFileObjectsFromPaths(java));
      if (own) new OwnDecls().init(task, "root=" + root, "out=" + out);
      else new RoteIndex().init(task, "root=" + root, "out=" + out);
      if (!task.call()) throw new IOException("Java compilation failed; supply exact classpath");
    }
  }

  private static void configure(StandardJavaFileManager fm, List<Path> cp) throws IOException {
    fm.setLocationFromPaths(StandardLocation.CLASS_PATH, cp);
    fm.setLocationFromPaths(StandardLocation.SOURCE_PATH, List.of());
  }

  static JsonObject readObject(Path path) throws IOException {
    if (Files.size(path) > Archives.ENTRY_BYTES) throw new IOException("Extractor output exceeds size limit");
    try (var reader = Files.newBufferedReader(path)) { return JsonParser.parseReader(reader).getAsJsonObject(); }
  }

  private Producer() {}
}
